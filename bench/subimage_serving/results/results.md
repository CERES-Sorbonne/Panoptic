Machine: Apple M4 Pro, 14 cores, Python 3.13.12, Pillow 11.3.0, libvips 8.18
Corpus: 100 images (seed 42), formats ['jpeg', 'mpo'], 635x964 .. 7360x4912, median 4.9 Mpx, mean file 2.39 MB
Target: fit in 256x256, JPEG q75 (same as the stored 'small' type). Per-request times; 'page 100' = wall time for 100 requests.

| variant | cache | mode | p50 ms | p95 ms | max ms | page 100 (s) | out bytes mean | p50 ms by area 5/25/60% |
|---|---|---|---:|---:|---:|---:|---:|---|
| pil_draft | first-touch (no purge) | single x1 | 12.46 | 72.72 | 195.7 | 2.243 | 7780 | 17.1/12.2/12.0 |
| stored_small | warm | single x1 | 0.01 | 0.01 | 0.2 | 0.001 | 8665 | 0.0 |
| stored_small | warm | threads x14 | 0.58 | 1.68 | 2.3 | 0.006 | 8665 | 0.6 |
| stored_small | warm | processes x14 | 0.02 | 0.03 | 0.3 | 0.005 | 8665 | 0.0 |
| pil_full | warm | single x1 | 17.17 | 82.21 | 213.2 | 2.938 | 7895 | 17.0/17.8/18.6 |
| pil_full | warm | threads x14 | 44.72 | 190.07 | 342.9 | 0.556 | 7895 | 45.6/44.7/54.1 |
| pil_full | warm | processes x14 | 32.37 | 118.63 | 303.3 | 0.382 | 7895 | 30.9/32.9/35.4 |
| pil_draft | warm | single x1 | 11.99 | 69.49 | 173.5 | 2.115 | 7780 | 15.5/11.9/10.6 |
| pil_draft | warm | threads x14 | 21.27 | 108.41 | 235.3 | 0.295 | 7780 | 23.6/20.6/18.6 |
| pil_draft | warm | processes x14 | 18.26 | 109.57 | 267.9 | 0.266 | 7780 | 22.4/16.7/15.4 |
| crop_large | warm | single x1 | 2.34 | 3.37 | 4.2 | 0.238 | 7782 | 1.8/2.3/3.0 |
| crop_large | warm | threads x14 | 7.87 | 11.12 | 17.1 | 0.058 | 7782 | 6.9/7.7/8.6 |
| crop_large | warm | processes x14 | 3.58 | 7.51 | 12.8 | 0.031 | 7782 | 2.5/3.4/4.3 |
| crop_small | warm | single x1 | 0.19 | 0.33 | 0.7 | 0.020 | 3288 | 0.2/0.2/0.2 |
| crop_small | warm | threads x14 | 1.82 | 3.24 | 4.5 | 0.014 | 3288 | 1.8/1.7/1.9 |
| crop_small | warm | processes x14 | 0.30 | 0.57 | 0.9 | 0.007 | 3288 | 0.3/0.3/0.3 |
| vips_full | warm | single x1 | 19.06 | 83.60 | 212.9 | 3.021 | 8130 | 19.1/19.4/19.5 |
| vips_full | warm | threads x14 | 55.97 | 166.33 | 296.8 | 0.591 | 8130 | 54.9/56.2/56.6 |
| vips_full | warm | processes x14 | 43.27 | 175.42 | 409.7 | 0.516 | 8130 | 41.9/44.8/44.0 |
| vips_shrink | warm | single x1 | 14.10 | 74.68 | 204.7 | 2.357 | 7997 | 16.3/13.9/12.6 |
| vips_shrink | warm | threads x14 | 49.24 | 163.61 | 279.5 | 0.480 | 7997 | 52.6/48.7/48.2 |
| vips_shrink | warm | processes x14 | 26.65 | 123.46 | 297.4 | 0.328 | 7997 | 31.5/21.6/22.4 |

Precompute (29130 boxes = 2913 images x 10, single thread): decode 33.8 ms/image + crop/encode 2.73 ms/box, 7.8 KB/box -> 178 CPU-s standalone (79 CPU-s extra if done while import already has the image decoded), 227 MB in media.db
