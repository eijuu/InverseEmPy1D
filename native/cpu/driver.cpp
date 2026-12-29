// InverseEmPy1D
// Copyright 2026 Bashkeev Aiur Saianovich by Siberian School of Geoscience (iPolytech)
//
// Licensed under the Apache License, Version 2.0 (the "License");
// you may not use this file except in compliance with the License.
// You may obtain a copy of the License at
//
//     http://www.apache.org/licenses/LICENSE-2.0
//
// Unless required by applicable law or agreed to in writing, software
// distributed under the License is distributed on an "AS IS" BASIS,
// WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
// See the License for the specific language governing permissions and
// limitations under the License.


// Baseline ABI dispatcher. Never execute vector code before checking OS support.
#include <limits.h>
#include <stdint.h>
#ifdef IE_X86
#include <cpuid.h>
#endif
#ifdef _WIN32
#define API extern "C" __declspec(dllexport)
#else
#define API extern "C" __attribute__((visibility("default")))
#endif

using Kernel = int(int, int, int, int, int, const double*, const double*, const int*, double*);
extern "C" Kernel ie_scalar;
#ifdef IE_X86
extern "C" Kernel ie_avx2, ie_avx512;
#endif

API int ie_cpu_width() {
#ifdef IE_X86
    unsigned a,b,c,d,lo,hi;
    if (!__get_cpuid(1, &a,&b,&c,&d)) return 1;
    const unsigned need = bit_AVX | bit_OSXSAVE | bit_FMA;
    if ((c & need) != need) return 1;
    __asm__ volatile ("xgetbv" : "=a"(lo), "=d"(hi) : "c"(0));
    if ((lo & 6) != 6 || !__get_cpuid_count(7, 0, &a,&b,&c,&d) || !(b & bit_AVX2)) return 1;
    if ((lo & 0xe6) == 0xe6 && (b & bit_AVX512F)) return 8;
    return 4;
#else
    return 1;
#endif
}

// Geometry: two heights, nf (omega*mu, omega*epsilon) pairs, ns*nk squared
// wavenumbers, nk J1 weights and ns source factors. Output: [rows,nf,2] FP64.
// A caller can request a narrower kernel, including scalar for reference tests.
API int ie_cpu_solve(int width, int nf, int ns, int nk, int layers, int nr,
                     const double* geom, const double* m, const int* rows, double* out) {
    if (!geom || !m || !rows || !out || nf<=0 || ns<=0 || nk<=0 || layers<=0 ||
        layers>INT_MAX/2 || nr<=0 || nr>2*layers || 2LL*nf+2+1LL*ns*nk+nk+ns>INT_MAX)
        return 1;
    int next=1;
    for (int i=0; i<2*layers-1; ++i) {
        if (rows[i] && rows[i] != next++) return 1;
    }
    if (next != nr || width>ie_cpu_width()) return 1;
    Kernel* compute;
    switch (width) {
        case 1: compute=ie_scalar; break;
#ifdef IE_X86
        case 4: compute=ie_avx2; break;
        case 8: compute=ie_avx512; break;
#endif
        default: return 1;
    }
    return compute(nf, ns, nk, layers, nr, geom, m, rows, out);
}
