package net.episteme.app.push

import android.app.Activity
import android.content.Context
import android.util.Log
import org.unifiedpush.android.connector.UnifiedPush

internal const val TAG = "EpistemePush"

/** UnifiedPush registration (0064). The distributor is whichever UnifiedPush
 * app the phone has, on the reader's phone ntfy; it hands this app an endpoint
 * on ntfy's server and [EpistemePushService] hands that to Episteme. */
object Push {
    /** Register on every start, as the connector recommends: the distributor
     * answers each registration with the endpoint again, so an endpoint the
     * server never got (Tailscale off, server down) arrives on the next launch. */
    fun register(activity: Activity) {
        UnifiedPush.tryUseCurrentOrDefaultDistributor(activity) { found ->
            if (found) {
                UnifiedPush.register(activity, messageForDistributor = "Episteme")
            } else {
                Log.w(TAG, "No UnifiedPush distributor installed; notifications are off")
            }
        }
    }

    // The endpoint the server was last given, so the one the distributor takes
    // back can be deleted there: onUnregistered names the instance, not the URL.
    private const val PREFS = "push"
    private const val KEY_ENDPOINT = "endpoint"

    internal fun savedEndpoint(context: Context): String? =
        context.getSharedPreferences(PREFS, Context.MODE_PRIVATE).getString(KEY_ENDPOINT, null)

    internal fun saveEndpoint(context: Context, url: String?) {
        context.getSharedPreferences(PREFS, Context.MODE_PRIVATE).edit()
            .apply { if (url == null) remove(KEY_ENDPOINT) else putString(KEY_ENDPOINT, url) }
            .apply()
    }
}
