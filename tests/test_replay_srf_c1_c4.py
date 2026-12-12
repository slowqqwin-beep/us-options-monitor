import importlib.util, pathlib
spec = importlib.util.spec_from_file_location("replay", pathlib.Path(__file__).parent.parent / "scripts" / "replay_srf_c1_c4.py")
mod = importlib.util.module_from_spec(spec); spec.loader.exec_module(mod)
def test_synthetic(): assert mod.self_test()
def test_window():
    days = ["2025-10-15","2025-10-16","2025-10-17","2025-10-30","2025-10-31","2025-11-03"]
    win = mod.month_end_window(days)
    assert "2025-10-16" not in win and "2025-10-31" in win and "2025-11-03" in win
if __name__ == "__main__":
    test_synthetic(); test_window(); print("tests PASS")
