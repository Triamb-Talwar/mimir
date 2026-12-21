package com.triamb.mimir_app

/** phone.screenshot: a JPEG of the screen as base64, via the accessibility service. */
fun captureScreen(maxWidth: Int, cb: (String?) -> Unit) =
    MimirAccessibilityService.captureScreen(maxWidth, cb)
