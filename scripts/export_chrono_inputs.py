# SPDX-License-Identifier: GPL-3.0-or-later
"""Export the active scene's Chrono bindings without modifying the source .blend.

Blender --background --factory-startup --disable-autoexec model.blend
        --python-exit-code 1 --python scripts/export_chrono_inputs.py -- output_directory [subframes]
"""

import argparse
from pathlib import Path
import sys

import bpy

sys.path.insert(0, str(Path(__file__).resolve().parent))
import chrono_blender


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('directory', type=Path, help='新目录或现有空目录')
    parser.add_argument('subframes', type=int, nargs='?', help='每帧采样次数，默认采用场景中的设置')
    args = parser.parse_args(sys.argv[sys.argv.index('--')+1:] if '--' in sys.argv else [])
    if args.subframes is not None and args.subframes < 1:
        parser.error('每帧采样次数必须是正整数。')
    if not hasattr(bpy.types.Scene, 'chrono_model'):
        chrono_blender.register()
    manifest = chrono_blender.export_scene(bpy.context, args.directory, args.subframes)
    print('Exported', manifest['name'], args.directory.resolve(), flush=True)


if __name__ == '__main__':
    main()
