# SPDX-License-Identifier: GPL-3.0-or-later
"""Generate the editable Blender examples and the corresponding version 2 model packages."""

import argparse
from pathlib import Path
import sys

import bpy

sys.path.insert(0, str(Path(__file__).resolve().parent))
import chrono_blender as addon
from chrono_topology import read_model


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('directory', type=Path)
    parser.add_argument('--blend', action='store_true', help='Also write one editable .blend per example')
    parser.add_argument('--example', choices=[key for key, *_ in addon.EXAMPLES], action='append')
    args = parser.parse_args(sys.argv[sys.argv.index('--')+1:] if '--' in sys.argv else [])
    if not bpy.app.background:
        parser.error('请在 Blender 后台模式运行。')
    addon.register()
    for key, *_ in addon.EXAMPLES:
        if args.example and key not in args.example:
            continue
        directory = args.directory.resolve() / key
        editable = directory.with_suffix('.blend')
        if args.blend and editable.exists():
            parser.error(f'已有同名示例文件 {editable}')
        bpy.ops.wm.read_factory_settings(use_empty=True)
        empty = bpy.context.scene
        addon.example_scene(bpy.context, key)
        bpy.data.scenes.remove(empty)
        addon.export_scene(bpy.context, directory)
        model = read_model(directory / 'model.json')
        print('Validated', model['name'], directory, flush=True)
        if args.blend:
            bpy.ops.wm.save_as_mainfile(filepath=str(editable), compress=True)


if __name__ == '__main__':
    main()
