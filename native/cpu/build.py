# InverseEmPy1D
# Copyright 2026 Bashkeev Aiur Saianovich by Siberian School of Geoscience (iPolytech)
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.


"""Build the standalone CPU solver with Clang/GCC or Zig."""
import argparse
import os
from pathlib import Path
import platform
import shutil
import subprocess
import sys

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
BUILD = ROOT / 'build' / 'cpu_native'


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--zig', type=Path)
    parser.add_argument('--output-dir', type=Path, default=ROOT / 'lib')
    parser.add_argument('--scalar', action='store_true', help='Omit x86 SIMD kernels')
    args = parser.parse_args()
    BUILD.mkdir(parents=True, exist_ok=True)
    compiler = [str(args.zig.resolve()), 'c++'] if args.zig else [os.getenv('CXX', 'c++')]
    win = sys.platform == 'win32'
    name = 'empymod_cpu.dll' if win else 'libempymod_cpu.so'
    options = ['-std=c++17', '-O3', '-fno-exceptions', '-fno-rtti', '-fno-math-errno',
               '-fvisibility=hidden', '-ffp-contract=on']
    if args.zig:
        options += ['-nostdlib++', '-mcpu=baseline']
    if not win:
        options += ['-fPIC']
    objects = []

    def compile_object(source, target, flags):
        obj = target+'.o'
        subprocess.run(compiler+options+flags+['-c', str(HERE/source), '-o', obj],
                       cwd=BUILD, check=True)
        objects.append(obj)

    simd = not args.scalar and platform.machine().lower() in ('x86_64', 'amd64')
    compile_object('driver.cpp', 'driver', ['-DIE_X86'] if simd else [])
    compile_object('forward.cpp', 'scalar', ['-DLANES=1', '-DENTRY=ie_scalar'])
    if simd:
        for arch, width in [('avx2', 4), ('avx512f', 8)]:
            entry = 'ie_avx2' if width == 4 else 'ie_avx512'
            flags = ['-mavx2', '-mfma']
            if width == 8:
                flags += ['-mavx512f']
                if args.zig:
                    flags += ['-mevex512']
            compile_object('forward.cpp', arch, [f'-DLANES={width}', '-DENTRY='+entry, *flags])
    subprocess.run(compiler+options+['-shared', '-s', *objects, '-o', name], cwd=BUILD, check=True)
    args.output_dir.mkdir(parents=True, exist_ok=True)
    print(shutil.copy2(BUILD/name, args.output_dir/name))


if __name__ == '__main__':
    main()
