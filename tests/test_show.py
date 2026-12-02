"""heatguard show: grouping, meanings, roles."""

from heatguard.profiles import ProfileSensorSource, load_profile
from heatguard.show import render

from conftest import GB10_PROFILE, make_sysfs


def screen(tmp_path):
    thermal, hw = make_sysfs(str(tmp_path))
    profile = load_profile(GB10_PROFILE)
    src = ProfileSensorSource(profile, thermal, hw)
    settings = {"_profile": profile, "stop_c": 92.0, "component_stop_devices": ["nvme"]}
    return render(src.read(), settings, None, {"dmi_product": "Acer Veriton GN100"}, "now")


def test_show_groups_points_and_copies(tmp_path):
    lines = screen(tmp_path).splitlines()
    assert "gb10 (provisional) on Acer Veriton GN100" in lines[0]
    assert "stop level 92.0 C (15.3 C headroom)" in lines[1]
    assert "cover 7 physical points" in lines[2]
    names = [ln.split()[0] for ln in lines if ln.startswith("  ") and ln.split()[0] != "sensor"]
    i = names.index("zone0")
    assert set(names[i + 1:i + 3]) == {"acpitz.temp1", "spbm.tj_max"}  # copies right under their point


def test_show_meanings_and_roles(tmp_path):
    text = screen(tmp_path)
    assert "package max (hottest point of the chip)" in text
    assert "copy of zone5, read by the spark_hwmon" in text
    nvme = [ln for ln in text.splitlines() if ln.strip().startswith("nvme.composite")][0]
    assert "SSD: whole-drive temperature" in nvme and "82.85 max" in nvme and "stops batch at its limit" in nvme
    dla = [ln for ln in text.splitlines() if ln.strip().startswith("spbm.dla")][0]
    assert "ignored (invalid)" in dla and "-0.3" in dla
    wifi = [ln for ln in text.splitlines() if ln.strip().startswith("mt7925_phy0")][0]
    assert "Wi-Fi chip" in wifi and "recorded (no limit published)" in wifi
