from gateway.tools import _shell_refusal


def test_phone_terminal_allows_driving_and_reading():
    for ok in ("am start -a android.settings.BLUETOOTH_SETTINGS", "cmd bluetooth_manager enable",
               "dumpsys bluetooth_manager", "input tap 400 1000", "settings get global bluetooth_on", "getprop ro.product.model"):
        assert _shell_refusal(ok) is None, ok


def test_phone_terminal_refuses_anything_that_could_touch_his_limits():
    for bad in ("pm uninstall com.triamb.mimir_app", "cmd bluetooth_manager factoryReset", "settings put secure x 1",
                "dumpsys x; pm clear com.triamb.mimir_app", "am start $(pm list packages)", "input tap 1 1 && rm -rf /sdcard",
                "am force-stop com.triamb.mimir_app", "appops set x", "", "dumpsys x | sh"):
        assert _shell_refusal(bad), bad
