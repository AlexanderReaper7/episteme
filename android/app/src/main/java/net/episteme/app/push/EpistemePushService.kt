package net.episteme.app.push

import android.util.Log
import kotlinx.coroutines.launch
import kotlinx.serialization.SerializationException
import net.episteme.app.EpistemeApplication
import net.episteme.app.data.PushNotice
import org.unifiedpush.android.connector.FailedReason
import org.unifiedpush.android.connector.PushService
import org.unifiedpush.android.connector.data.PushEndpoint
import org.unifiedpush.android.connector.data.PushMessage

/** What the distributor calls (0064): a new endpoint goes to the server, a
 * message becomes a notification, and a taken-back endpoint is deleted there. */
class EpistemePushService : PushService() {
    private val app get() = application as EpistemeApplication

    override fun onNewEndpoint(endpoint: PushEndpoint, instance: String) {
        // The server encrypts every push and refuses an endpoint without keys,
        // so registering one would only fail there. The connector always makes them.
        val keys = endpoint.pubKeySet ?: run { Log.w(TAG, "Endpoint without Web Push keys; not registered"); return }
        val previous = Push.savedEndpoint(this)
        app.scope.launch {
            try {
                app.api.registerPush(endpoint.url, keys.pubKey, keys.auth)
                Push.saveEndpoint(this@EpistemePushService, endpoint.url)
                if (previous != null && previous != endpoint.url) app.api.unregisterPush(previous)
            } catch (e: Exception) {
                // Registered again on the next launch, which re-sends this endpoint.
                Log.w(TAG, "Could not register the push endpoint: $e")
            }
        }
    }

    override fun onMessage(message: PushMessage, instance: String) {
        // Every push from Episteme is encrypted to this device's keys, so one
        // that does not decrypt was written by someone else.
        if (!message.decrypted) {
            Log.w(TAG, "Dropped a push that did not decrypt")
            return
        }
        val notice = try {
            app.api.json.decodeFromString<PushNotice>(message.content.decodeToString())
        } catch (e: SerializationException) {
            Log.w(TAG, "Dropped a push that is not a notice: $e")
            return
        }
        Notifications.show(this, notice)
    }

    override fun onUnregistered(instance: String) {
        val url = Push.savedEndpoint(this) ?: return
        Push.saveEndpoint(this, null)
        app.scope.launch {
            try {
                app.api.unregisterPush(url)
            } catch (e: Exception) {
                // The server deletes it anyway at the first push, on ntfy's 404.
                Log.w(TAG, "Could not unregister the push endpoint: $e")
            }
        }
    }

    override fun onRegistrationFailed(reason: FailedReason, instance: String) {
        Log.w(TAG, "UnifiedPush registration failed: $reason")
    }
}
