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


// Isotropic TE field and reverse derivatives, one calling thread per sounding.
// Compile once per lane width. The public ABI is in driver.cpp.
#include <math.h>
#include <stdlib.h>
#include <stdint.h>
#include <string.h>
#if LANES > 1
#include <immintrin.h>
#endif

namespace {
#if LANES == 1
using V = double;
inline V root(V a) { return sqrt(a); }
inline V absolute(V a) { return fabs(a); }
#else
using V = double __attribute__((vector_size(8*LANES)));
using I = long long __attribute__((vector_size(8*LANES)));
inline V root(V a) {
#if LANES == 4
    return _mm256_sqrt_pd(a);
#else
    return _mm512_sqrt_pd(a);
#endif
}
inline V nearest(V a) {
#if LANES == 4
    return _mm256_round_pd(a, _MM_FROUND_TO_NEAREST_INT | _MM_FROUND_NO_EXC);
#else
    return _mm512_roundscale_pd(a, _MM_FROUND_TO_NEAREST_INT | _MM_FROUND_NO_EXC);
#endif
}
inline V absolute(V a) { return a < 0. ? -a : a; }
#endif

inline V splat(double x) { return V{} + x; }

struct Z {
    V x, y;
    Z operator+(Z b) const { return {x+b.x, y+b.y}; }
    Z operator-(Z b) const { return {x-b.x, y-b.y}; }
    Z operator*(Z b) const { return {x*b.x-y*b.y, x*b.y+y*b.x}; }
    Z operator*(V a) const { return {x*a, y*a}; }
    Z inverse() const {
        V inv = 1. / (x*x+y*y);
        return {x*inv, -y*inv};
    }
};

inline Z gamma_te(V a, double b) {
    // a = lambda^2 - omega^2 mu epsilon, b = omega mu sigma > 0.
    V t = root(0.5*(root(a*a+b*b)+absolute(a)));
    V small = (0.5*b)/t;
    return {a >= 0. ? t : small, a >= 0. ? small : t};
}

inline Z propagate(Z g, double distance) {
    V x = g.x*(-distance), y = g.y*(-distance);
#if LANES == 1
    V amplitude = exp(x);
    return {amplitude*cos(y), amplitude*sin(y)};
#else
    // Keep the vector polynomials on |x| <= ln(2)/2, |y| <= pi/4.
    // Split constants preserve the low bits during argument reduction.
    // Use libm for subnormal amplitudes and large phases.
    auto special = (x < -707.) | (y < -1024.);
    V u = special ? V{} : x, v = special ? V{} : y;
    V n = nearest(u * 1.44269504088896340736);
    V r = (u - n*0.69314718036912381649) - n*1.90821492927058770002e-10;
    I exponent = (__builtin_convertvector(n, I) + 1023LL) << 52;
    V scale;
    memcpy(&scale, &exponent, sizeof(V));
    // Taylor through order 14. Truncation below 1e-18 on the reduced interval.
    V pe = splat(1./87178291200.);
    pe = pe*r+1./6227020800.; pe = pe*r+1./479001600.;
    pe = pe*r+1./39916800.;   pe = pe*r+1./3628800.;
    pe = pe*r+1./362880.;     pe = pe*r+1./40320.;
    pe = pe*r+1./5040.;       pe = pe*r+1./720.;
    pe = pe*r+1./120.;        pe = pe*r+1./24.;
    pe = pe*r+1./6.;          pe = pe*r+0.5;
    V amplitude = scale*((pe*r+1.)*r+1.);
    V q = nearest(v*0.63661977236758134308);
    V z = (v - q*1.57079632673412561417) - q*6.07710050650619224932e-11;
    V w = -z*z;
    V ps = splat(1./355687428096000.);
    ps = ps*w+1./1307674368000.; ps = ps*w+1./6227020800.;
    ps = ps*w+1./39916800.;      ps = ps*w+1./362880.;
    ps = ps*w+1./5040.;          ps = ps*w+1./120.;
    ps = ps*w+1./6.;
    V pc = splat(1./6402373705728000.);
    pc = pc*w+1./20922789888000.; pc = pc*w+1./87178291200.;
    pc = pc*w+1./479001600.;      pc = pc*w+1./3628800.;
    pc = pc*w+1./40320.;          pc = pc*w+1./720.;
    pc = pc*w+1./24.;             pc = pc*w+0.5;
    V s = z*(1.+w*ps), c = 1.+w*pc;
    I quadrant = __builtin_convertvector(q, I);
    V re = ((quadrant & 1LL) != 0) ? -s : c;
    V im = ((quadrant & 1LL) != 0) ? c : s;
    Z result = {amplitude*(((quadrant & 2LL) != 0) ? -re : re),
                amplitude*(((quadrant & 2LL) != 0) ? -im : im)};
    for (int i=0; i<LANES; ++i) {
        if (special[i]) {
            double e = exp(x[i]);
            result.x[i] = e*cos(y[i]);
            result.y[i] = e*sin(y[i]);
        }
    }
    return result;
#endif
}

struct Layer {
    Z gamma, propagation, term, local, inv_sum, inv_denom;
};

template<bool jac>
inline void sample(const double* m, const int* rows, int layers, V a, double omega,
                   double source, double receiver, V weight, Layer* tape, Z* acc) {
    // m = [sigma, h in metres], rows = one-based output indices or zero if fixed.
    const Z one = {splat(1.), V{}};
    Z g = gamma_te(a, omega*m[layers-1]), reflection{};
    for (int j=layers-1; j>=0; --j) {
        Z above = gamma_te(a, omega*(j ? m[j-1] : 5e-15));
        Z inv = (above+g).inverse();
        Z local = (above-g)*inv;
        Z p = j == layers-1 ? Z{} : propagate(g, 2.*m[layers+j]);
        Z term = reflection*p;
        Z denom = (one+local*term).inverse();
        reflection = (local+term)*denom;
        if constexpr (jac) tape[j] = {g, p, term, local, inv, denom};
        g = above;
    }
    Z direct = propagate(g, fabs(source-receiver));
    Z travel = propagate(g, source+receiver);
    Z factor = g.inverse()*weight;
    acc[0] = acc[0]+(direct+reflection*travel)*factor;
    if constexpr (!jac) return;

    Z sensitivity = factor*travel, pending{};
    // Complex chain rule for a complex spectrum with real log parameters.
    for (int j=0; j<layers; ++j) {
        const Layer& l = tape[j];
        Z common = sensitivity*l.inv_denom*l.inv_denom;
        Z dr = common*(one-l.term*l.term);
        Z boundary = dr*l.inv_sum*l.inv_sum*splat(2.);
        if (j && rows[j-1]) {
            Z dg = Z{V{}, splat(-0.5*omega*m[j-1])}*g.inverse();
            acc[rows[j-1]] = acc[rows[j-1]]+(pending+boundary*l.gamma)*dg;
        }
        pending = Z{}-boundary*g;
        if (j<layers-1) {
            Z dt = common*(one-l.local*l.local);
            Z path = dt*l.term*splat(-2.*m[layers+j]);
            pending = pending+path;
            if (rows[layers+j]) acc[rows[layers+j]] = acc[rows[layers+j]]+path*l.gamma;
            sensitivity = dt*l.propagation;
        }
        g = l.gamma;
    }
    if (rows[layers-1]) {
        Z dg = Z{V{}, splat(-0.5*omega*m[layers-1])}*g.inverse();
        acc[rows[layers-1]] = acc[rows[layers-1]]+pending*dg;
    }
}

inline double sum(V v) {
#if LANES == 1
    return v;
#else
    double out = 0;
    for (int i=0; i<LANES; ++i) out+=v[i];
    return out;
#endif
}

template<bool jac>
int solve(int nf, int ns, int nk, int layers, int nr, const double* geom,
          const double* model, const int* rows, double* out) {
    // Each call owns its scratch. No shared writable state or nested thread pool.
    const size_t tape_size = jac ? layers*sizeof(Layer) : 0;
    void* memory = malloc(tape_size + 2*nr*sizeof(Z) + 63);
    if (!memory) return 2;
    auto* workspace = reinterpret_cast<unsigned char*>((uintptr_t(memory)+63) & ~uintptr_t(63));
    Layer* tape = reinterpret_cast<Layer*>(workspace);
    Z* acc = reinterpret_cast<Z*>(workspace+tape_size);
    Z* field = acc+nr;
    const double* base = geom+2+2*nf;
    const double* weights = base+size_t(ns)*nk;
    const double* factors = weights+nk;
    for (int f=0; f<nf; ++f) {
        const double omega = geom[2+2*f];
        const double displacement = omega*geom[3+2*f];
        memset(field, 0, nr*sizeof(Z));
        for (int s=0; s<ns; ++s) {
            const double* lambda2 = base+size_t(s)*nk;
            memset(acc, 0, nr*sizeof(Z));
            for (int k=0; k<nk; k+=LANES) {
                V u{}, w{};
                size_t bytes = sizeof(double)*((nk-k < LANES) ? nk-k : LANES);
                memcpy(&u, lambda2+k, bytes);
                memcpy(&w, weights+k, bytes);
                sample<jac>(model, rows, layers, u-displacement, omega, geom[0], geom[1],
                            u*w, tape, acc);
            }
            for (int r=0; r<nr; ++r) field[r] = field[r]+acc[r]*splat(factors[s]);
        }
        for (int r=0; r<nr; ++r) {
            size_t i = 2*(size_t(r)*nf+f);
            out[i] = -omega*sum(field[r].y);
            out[i+1] = omega*sum(field[r].x);
        }
    }
    free(memory);
    return 0;
}
} // namespace

extern "C" int ENTRY(int nf, int ns, int nk, int layers, int nr,
                     const double* geom, const double* m, const int* rows, double* out) {
    return (nr > 1 ? solve<true> : solve<false>)(nf, ns, nk, layers, nr, geom, m, rows, out);
}
