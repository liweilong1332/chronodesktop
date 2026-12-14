"""Local browser interface for Chrono cable calculations."""

import argparse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import sys
import traceback
from urllib.parse import parse_qs, urlsplit
from urllib.request import urlopen
import webbrowser

# The project's embedded Python does not add the script directory to sys.path.
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from chrono_runs import DEFAULTS, RunManager
from chrono_model import choose_input_directory, draft_source, inspect_model, list_models, save_model
from chrono_topology import MATERIAL, flexible, load_model, compatible
from chrono_report import render_report
from chrono_quality import TIME_LABELS
import chrono_analysis
from chrono_viewer import preview_data, viewer_data

ANALYSIS = HERE.parent
PORT = 48761
APPLICATION = 'chrono-cable-workbench'
WORKBENCH_VERSION = 4
BLENDER = Path('C:/Program Files/Blender Foundation/Blender 5.3/blender.exe')


def configuration(base, blender):
    directory = (base / 'examples' / 'triple').resolve()
    model = load_model(directory)
    defaults = dict(DEFAULTS, clearance=blender is not None, input_dir=str(directory),
                    model_id=model['id'], until=model['motion']['end_frame'])
    defaults.update({key: model['cables'][0][key] for key in MATERIAL})
    return {
        'model': model,
        'application': APPLICATION,
        'workbench_version': WORKBENCH_VERSION,
        'defaults': defaults,
        'can_delete_runs': True,
        'can_verify_steps': True,
        'time_labels': TIME_LABELS,
        'blender_available': blender is not None,
        'model_name': model['name'],
        'input_label': model['name'],
    }


class WorkbenchServer(ThreadingHTTPServer):
    # A second launcher should reuse the running application, not start a second
    # calculation manager against the same result directory.
    allow_reuse_address = sys.platform != 'win32'


class WorkbenchHandler(BaseHTTPRequestHandler):
    def send_data(self, content, content_type, status=200):
        self.send_response(status)
        self.send_header('Content-Type', content_type)
        self.send_header('Content-Length', str(len(content)))
        self.send_header('Cache-Control', 'no-store')
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.end_headers()
        self.wfile.write(content)

    def send_json(self, payload, status=200):
        content = json.dumps(payload, ensure_ascii=False, allow_nan=False).encode('utf-8')
        self.send_data(content, 'application/json; charset=utf-8', status)

    def local_request(self):
        hosts = {f'127.0.0.1:{self.server.server_port}', f'localhost:{self.server.server_port}'}
        origin = self.headers.get('Origin')
        if self.headers.get('Host') in hosts and (origin is None or origin in {f'http://{host}' for host in hosts}):
            return True
        self.send_json({'error': '请从本机仿真界面提交请求。'}, 403)
        return False

    def read_json(self):
        if self.headers.get_content_type() != 'application/json':
            raise ValueError('请求须使用 JSON 参数。')
        size = int(self.headers.get('Content-Length', '0'))
        if not 0 < size <= 2 * 1024 * 1024:
            raise ValueError('请求参数为空或超出允许的大小。')
        try:
            data = json.loads(self.rfile.read(size))
        except (ValueError, UnicodeError) as exc:
            raise ValueError('无法读取请求参数。') from exc
        if not isinstance(data, dict):
            raise ValueError('请求参数须为 JSON 对象。')
        return data

    def do_GET(self):
        if not self.local_request():
            return
        self.dispatch('GET')

    def do_POST(self):
        if not self.local_request():
            return
        self.dispatch('POST')

    def dispatch(self, method):
        url = urlsplit(self.path)
        path = url.path
        parts = path.strip('/').split('/')
        manager = self.server.manager
        try:
            if method == 'GET':
                if path in self.server.assets:
                    filename, content_type = self.server.assets[path]
                    self.send_data(filename.read_bytes(), content_type)
                    return
                if path == '/favicon.ico':
                    self.send_data(b'', 'image/x-icon', 204)
                    return
                if path == '/api/config':
                    self.send_json(self.server.config)
                    return
                if path == '/api/models':
                    self.send_json({'models': list_models(manager.base, manager.library)})
                    return
                if path == '/api/runs':
                    self.send_json(manager.workbench_state())
                    return
                if len(parts) == 3 and parts[:2] == ['api', 'runs']:
                    self.send_json(manager.get(parts[2]))
                    return
                if len(parts) == 4 and parts[:2] == ['api', 'runs']:
                    run_id, action = parts[2:]
                    if action == 'draft':
                        self.send_json(draft_source(manager.base, manager.get(run_id)))
                        return
                    folder = manager.result_folder(run_id)
                    query = {key: values[0] for key, values in parse_qs(url.query).items()}
                    if action == 'analysis':
                        self.send_json(chrono_analysis.analysis(folder))
                        return
                    if action == 'curves':
                        default_span = flexible(manager.get(run_id)['model'])[0]['id']
                        self.send_json(chrono_analysis.curve(folder, query.get('span', default_span),
                                                            query.get('metric', 'radius'), query.get('index', '0')))
                        return
                    if action == 'viewer':
                        self.send_data(viewer_data(folder), 'application/octet-stream')
                        return
                    if action == 'report':
                        baseline = query.get('baseline')
                        reference = baseline_result = None
                        if baseline and baseline != run_id:
                            base_folder = manager.result_folder(baseline)
                            reference = manager.get(baseline)
                            if not compatible(manager.get(run_id)['model'], reference['model']):
                                raise ValueError('基准算例的模型或分段连接关系不同，无法逐段比较。')
                            try:
                                baseline_result = chrono_analysis.analysis(base_folder)
                            except (OSError, ValueError):
                                pass
                        report = render_report(manager.get(run_id), chrono_analysis.analysis(folder), reference, baseline_result)
                        self.send_data(report.encode('utf-8'), 'text/html; charset=utf-8')
                        return
            elif path == '/api/runs':
                self.send_json(manager.create(self.read_json()), 201)
                return
            elif path == '/api/model/choose':
                self.read_json()
                self.send_json({'path': choose_input_directory()})
                return
            elif path == '/api/models':
                self.send_json(save_model(manager.base, manager.library, self.read_json()), 201)
                return
            elif path in ('/api/model/check', '/api/model/preview'):
                checked = inspect_model(manager.base, self.read_json())
                if path.endswith('/preview'):
                    self.send_data(preview_data(Path(checked['folder']), checked['model']), 'application/octet-stream')
                else:
                    self.send_json(checked)
                return
            elif path == '/api/batches':
                arguments = self.read_json()
                if arguments.keys() not in ({'params', 'lengths'}, {'params', 'lengths', 'young'}):
                    raise ValueError('请提供求解设置及各活动段的长度扫描列表。')
                self.send_json(manager.create_batch(**arguments), 201)
                return
            elif path in ('/api/queue/pause', '/api/queue/resume'):
                self.read_json()
                self.send_json(manager.set_paused(parts[-1] == 'pause'))
                return
            elif len(parts) == 4 and parts[:2] == ['api', 'batches']:
                self.read_json()
                if parts[3] == 'cancel':
                    self.send_json(manager.cancel_batch(parts[2]))
                    return
                if parts[3] == 'retry':
                    self.send_json(manager.retry_batch(parts[2]), 201)
                    return
            elif len(parts) == 4 and parts[:2] == ['api', 'runs']:
                arguments = self.read_json()
                run_id, action = parts[2:]
                if action == 'cancel':
                    self.send_json(manager.cancel(run_id))
                    return
                if action == 'delete':
                    self.send_json(manager.delete(run_id))
                    return
                if action == 'replay':
                    self.send_json(manager.replay(run_id, arguments.get('color', 'fx'), arguments.get('limit'),
                                                  cycle=arguments.get('cycle'), frame=arguments.get('frame'),
                                                  view=arguments.get('view')))
                    return
                if action == 'retry':
                    self.send_json(manager.retry(run_id), 201)
                    return
                if action == 'folder':
                    self.send_json(manager.open_folder(run_id))
                    return
            self.send_json({'error': '找不到请求的页面或操作。'}, 404)
        except KeyError:
            self.send_json({'error': '找不到此算例。'}, 404)
        except ValueError as exc:
            self.send_json({'error': str(exc)}, 400)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            # A browser can reload while a calculation is in progress.
            pass
        except OSError as exc:
            self.send_json({'error': f'本机文件或程序操作失败：{exc}'}, 500)
        except Exception as exc:
            traceback.print_exc()
            self.send_json({'error': f'处理请求失败：{exc}'}, 500)

    def log_message(self, format, *args):
        # The browser polls progress, so reserve the console for useful messages.
        pass


def create_server(base_directory=ANALYSIS, port=PORT, *, runs_directory=None):
    base = Path(base_directory).resolve()
    blender = BLENDER if BLENDER.is_file() else None
    server = WorkbenchServer(('127.0.0.1', port), WorkbenchHandler)
    try:
        server.config = configuration(base, blender)
        server.manager = RunManager(base, blender, runs_directory=runs_directory)
        ui = base / 'web'
        server.assets = {
            '/': (ui / 'index.html', 'text/html; charset=utf-8'),
            '/assets/chrono_blender.py': (HERE / 'chrono_blender.py', 'application/octet-stream'),
            '/assets/GPL-3.0-or-later.txt': (base / 'LICENSES' / 'GPL-3.0-or-later.txt', 'text/plain; charset=utf-8'),
        }
        for name in ('vendor/three.module.min.js', 'vendor/OrbitControls.js',
                     *(asset.name for asset in ui.iterdir() if asset.suffix in ('.js', '.css'))):
            mime = 'text/css' if name.endswith('.css') else 'text/javascript'
            server.assets['/' + name] = (ui / name, mime + '; charset=utf-8')
        return server
    except Exception:
        server.server_close()
        raise


def already_running(url):
    try:
        with urlopen(url + 'api/config', timeout=2) as response:
            config = json.load(response)
            return config.get('application') == APPLICATION and config.get('workbench_version') == WORKBENCH_VERSION
    except (OSError, ValueError, AttributeError):
        return False


def main():
    parser = argparse.ArgumentParser(description='Chrono 线缆仿真界面')
    parser.add_argument('--no-browser', action='store_true', help='启动本机服务，手动打开浏览器')
    args = parser.parse_args()
    url = f'http://127.0.0.1:{PORT}/'
    try:
        server = create_server()
    except OSError as exc:
        if already_running(url):
            print(f'仿真界面已在运行：{url}')
            if not args.no_browser:
                webbrowser.open(url)
            return 0
        print(f'启动仿真界面失败：{exc}。如有旧版服务，请待计算完成后先退出旧版。', file=sys.stderr)
        return 1

    with server:
        print(f'Chrono 线缆仿真界面：{url}', flush=True)
        print('计算期间请保持本窗口打开。结束后按 Ctrl+C 停止服务。', flush=True)
        if not args.no_browser:
            webbrowser.open(url)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            print('\n正在停止计算服务…', flush=True)
        finally:
            server.manager.shutdown()
    return 0


if __name__ == '__main__':
    sys.exit(main())
