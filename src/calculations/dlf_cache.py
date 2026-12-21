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


from contextlib import contextmanager
from functools import lru_cache
from threading import RLock

import numpy as np
from empymod import transform

_lock = RLock()


@contextmanager
def cached_dlf_points():
    with _lock:
        original = transform.get_dlf_points
        filters = {}

        @lru_cache(maxsize=256)
        def grid(fid, shape, raw, step_shape, step_raw):
            inp = np.frombuffer(raw, dtype=np.float64).reshape(shape)
            step = np.frombuffer(step_raw, dtype=np.float64).reshape(step_shape)
            return original(filters[fid], inp, step)

        def cached(filt, inp, nr_per_dec):
            filters[id(filt)] = filt
            x = np.asarray(inp, dtype=np.float64)
            step = np.asarray(nr_per_dec, dtype=np.float64)
            return grid(id(filt), x.shape, x.tobytes(), step.shape, step.tobytes())

        transform.get_dlf_points = cached
        try:
            yield
        finally:
            transform.get_dlf_points = original
            grid.cache_clear()
