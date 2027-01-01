package com.hermesandroid.relay.notifications

import android.content.Context
import android.content.res.Configuration

/**
 * Nous Ink brand chrome for notifications: the electric-blue accent in light
 * mode and the brighter ink-blue at night, so shade icons, dots and accents
 * match the app brand in both themes.
 */
object NotificationBrand {
    private const val ACCENT_LIGHT = 0xFF0E18D6.toInt()
    private const val ACCENT_DARK = 0xFF5865E8.toInt()

    fun accent(context: Context): Int {
        val night =
            (context.resources.configuration.uiMode and Configuration.UI_MODE_NIGHT_MASK) ==
                Configuration.UI_MODE_NIGHT_YES
        return if (night) ACCENT_DARK else ACCENT_LIGHT
    }
}