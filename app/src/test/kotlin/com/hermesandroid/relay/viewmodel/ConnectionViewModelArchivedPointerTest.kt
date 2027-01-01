package com.hermesandroid.relay.viewmodel

import android.app.Application
import android.os.Looper
import androidx.test.core.app.ApplicationProvider
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Before
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.Shadows
import org.robolectric.annotation.Config
import org.robolectric.annotation.LooperMode

/**
 * [ConnectionViewModel.retireArchivedLastSessionPointer] (issue #917): a
 * last-session pointer aimed at a row that just got archived must be cleared
 * so cold start cannot reopen the hidden session.
 */
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [35])
@LooperMode(LooperMode.Mode.PAUSED)
class ConnectionViewModelArchivedPointerTest {
    private lateinit var application: Application

    @Before
    fun setUp() {
        application = ApplicationProvider.getApplicationContext()
    }

    @Test
    fun `retiring an archived last-session pointer clears last session id`() {
        val viewModel = ConnectionViewModel(application)
        viewModel.saveLastSessionId("sess-archived")
        assertEquals("sess-archived", viewModel.lastSessionId.value)

        viewModel.retireArchivedLastSessionPointer("sess-archived", archived = true)

        assertNull(viewModel.lastSessionId.value)
        Shadows.shadowOf(Looper.getMainLooper()).idle()
    }

    @Test
    fun `unarchived and foreign pointers are never retired`() {
        val viewModel = ConnectionViewModel(application)
        viewModel.saveLastSessionId("sess-keep")

        // A different session's archive must not touch this pointer.
        viewModel.retireArchivedLastSessionPointer("sess-other", archived = true)
        assertEquals("sess-keep", viewModel.lastSessionId.value)

        // Un-archiving is not a retirement trigger.
        viewModel.retireArchivedLastSessionPointer("sess-keep", archived = false)
        assertEquals("sess-keep", viewModel.lastSessionId.value)

        Shadows.shadowOf(Looper.getMainLooper()).idle()
    }
}
