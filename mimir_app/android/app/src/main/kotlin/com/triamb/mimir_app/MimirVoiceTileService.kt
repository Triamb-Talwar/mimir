package com.triamb.mimir_app

import android.content.Intent
import android.service.quicksettings.TileService

class MimirVoiceTileService : TileService() {
    override fun onClick() {
        super.onClick()
        val intent = Intent(this, MainActivity::class.java).apply {
            action = MainActivity.ACTION_VOICE_WAKE
            addFlags(Intent.FLAG_ACTIVITY_NEW_TASK or Intent.FLAG_ACTIVITY_SINGLE_TOP)
            putExtra(MainActivity.EXTRA_VOICE_WAKE, true)
        }
        startActivityAndCollapse(intent)
    }
}
