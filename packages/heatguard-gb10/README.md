# heatguard-gb10

The NVIDIA GB10 platform for [heatguard](https://github.com/deepakpanigrahy03/heatguard): sensors and profile for the DGX Spark, the Acer Veriton GN100 and other GB10 systems.

```bash
pip install heatguard-gb10            # also installs heatguard
pip install "heatguard-gb10[nvml]"    # optional: NVML for GPU power without nvidia-smi
heatguard probe --set platform=auto   # recognises the machine and lists every sensor
```

The profile is **provisional**: its values come from one Acer GN100 after cleaning its air intake and have not passed the validation gate. Protection needs `allow_provisional: true`. The values are operating values for that machine, not a vendor specification and not a guaranteed safe limit.

MIT. Copyright (c) 2026 MANTRA Labs.
