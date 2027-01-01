package com.hermesandroid.relay.notifications

import android.content.Intent
import android.os.Bundle
import com.hermesandroid.relay.MainActivity
import com.hermesandroid.relay.util.NavRouteRequest
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.withTimeout
import kotlinx.coroutines.withTimeoutOrNull
import org.junit.Assert.*
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.Robolectric
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [34])
class ChatNotificationIntentTest {
    @Test fun acceptedNotificationIntentIsConsumedOnceAcrossActivityRecreation() = runBlocking {
        val target = ChatNotificationTarget("connection", "profile", "session")
        val intent = Intent().putExtra(MainActivity.EXTRA_NAV_ROUTE, target.route())
        val consume = MainActivity::class.java.getDeclaredMethod("consumeNavRouteIntent", Intent::class.java)
            .apply { isAccessible = true }
        val first = Robolectric.buildActivity(MainActivity::class.java).get()
        consume.invoke(first, intent)
        assertFalse(intent.hasExtra(MainActivity.EXTRA_NAV_ROUTE))
        val recreated = Robolectric.buildActivity(MainActivity::class.java).get()
        consume.invoke(recreated, intent)
        assertEquals(target.route(), withTimeout(1_000) { NavRouteRequest.requests.first() })
        assertNull(withTimeoutOrNull(50) { NavRouteRequest.requests.first() })
    }

    /**
     * Issue #917: the consumed-nav-routes latch rides onSaveInstanceState, so a
     * re-created activity restoring from the saved bundle must not replay the
     * launch route even though the system re-delivers the original Intent with
     * its extras intact (the process-death / Recents case [removeExtra] alone
     * cannot cover).
     */
    @Test
    fun consumedNavRouteLatchSurvivesSavedInstanceStateRecreation() = runBlocking {
        // NavRouteRequest is a JVM singleton channel: drain anything an
        // earlier test left behind before asserting exact deliveries.
        while (withTimeoutOrNull(50) { NavRouteRequest.requests.first() } != null) {
            // drained
        }
        val target = ChatNotificationTarget("connection", "profile", "session")
        val route = target.route()

        val first = Robolectric.buildActivity(
            MainActivity::class.java,
            Intent().putExtra(MainActivity.EXTRA_NAV_ROUTE, route),
        )
        first.create()
        assertEquals(route, withTimeout(1_000) { NavRouteRequest.requests.first() })

        val saved = Bundle()
        first.saveInstanceState(saved)
        first.destroy()

        // Process-death restore: the system server hands back the ORIGINAL
        // launch Intent — extras and all — and onCreate reruns with the saved
        // latch restored from [saved].
        val replayed = Intent().putExtra(MainActivity.EXTRA_NAV_ROUTE, route)
        val recreated = Robolectric.buildActivity(MainActivity::class.java, replayed)
        recreated.create(saved)

        assertNull(withTimeoutOrNull(300) { NavRouteRequest.requests.first() })
    }
}
