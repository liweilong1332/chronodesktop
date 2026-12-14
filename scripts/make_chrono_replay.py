# SPDX-License-Identifier: GPL-3.0-or-later
"""Create a self-contained Blender replay from a completed workbench run.

Blender --background --factory-startup --disable-autoexec --python-exit-code 1
        --python scripts/make_chrono_replay.py -- --run-folder data/ui_runs/ID --output replay.blend
"""

import argparse
from pathlib import Path
import sys

import bpy

sys.path.insert(0, str(Path(__file__).resolve().parent))
from chrono_blender import import_run


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--run-folder', type=Path, required=True, help='工作台的已完成算例目录')
    parser.add_argument('--output', type=Path, required=True, help='独立的 .blend 回放文件')
    parser.add_argument('--view-frame', type=int, help='初始查看帧，默认使用模型循环起点或回放首帧')
    parser.add_argument('--overwrite', action='store_true')
    args = parser.parse_args(sys.argv[sys.argv.index('--')+1:] if '--' in sys.argv else [])
    if not bpy.app.background:
        parser.error('请在 Blender 后台模式运行。')
    output = args.output.resolve()
    if output.suffix.lower() != '.blend' or output == Path(bpy.data.filepath).resolve():
        parser.error('输出必须是与原始 Blender 文件不同的 .blend 文件。')
    if output.exists() and not args.overwrite:
        parser.error(f'输出已存在 {output}')
    bpy.ops.wm.read_factory_settings(use_empty=True)
    empty = bpy.context.scene
    replay = import_run(bpy.context, args.run_folder, args.view_frame)
    bpy.data.scenes.remove(empty)
    output.parent.mkdir(parents=True, exist_ok=True)
    if bpy.ops.wm.save_as_mainfile(filepath=str(output), compress=True, copy=True) != {'FINISHED'}:
        raise RuntimeError(f'无法保存 Blender 回放 {output}')
    print('Replay saved', output, 'frames', replay.frame_start, replay.frame_end, flush=True)


if __name__ == '__main__':
    main()
