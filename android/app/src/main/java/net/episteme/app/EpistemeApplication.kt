package net.episteme.app

import android.app.Application
import coil3.ImageLoader
import coil3.PlatformContext
import coil3.SingletonImageLoader
import coil3.network.okhttp.OkHttpNetworkFetcherFactory
import androidx.webkit.WebViewCompat
import androidx.webkit.WebViewStartUpConfig
import java.util.concurrent.Executors
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import java.io.File
import net.episteme.app.data.Api
import net.episteme.app.data.KeptAnswers
import net.episteme.app.push.Notifications
import okhttp3.Cache
import okhttp3.OkHttpClient

class EpistemeApplication : Application(), SingletonImageLoader.Factory {
    val client: OkHttpClient by lazy { OkHttpClient() }
    val api: Api by lazy {
        // The API's own client: its cache and its idea of whether the server
        // answers are the API's, and an image host that is down is neither (0068).
        // In the cache directory, which no backup takes and Android may empty.
        val kept = KeptAnswers()
        val cached = client.newBuilder().cache(Cache(File(cacheDir, "answers"), ANSWERS_BYTES)).addInterceptor(kept).build()
        Api(BuildConfig.BASE_URL, cached, kept)
    }

    /** For work a service starts and does not wait for, such as handing the
     * server a push endpoint: the process outlives the call that asked for it. */
    val scope = CoroutineScope(SupervisorJob() + Dispatchers.IO)

    override fun onCreate() {
        super.onCreate()
        // Before any push can arrive: a notification posted to a channel that does
        // not exist is dropped. Creating an existing channel changes nothing.
        Notifications.createChannels(this)
        // The first WebView in a process starts Chromium, and done lazily that
        // happens on the main thread when a diagram scrolls into view: on the
        // emulator it blocked input for over 5s and raised an ANR mid-fling. Started
        // here, the work runs on a background thread before anyone scrolls.
        try {
            WebViewCompat.startUpWebView(
                this,
                WebViewStartUpConfig.Builder(Executors.newSingleThreadExecutor()).build(),
                WebViewCompat.WebViewStartUpCallback { result ->
                    android.util.Log.i("Episteme", "WebView started, ${result.totalTimeInUiThreadMillis} ms on the UI thread")
                },
            )
        } catch (e: UnsupportedOperationException) {
            // An installed WebView too old for async start-up starts lazily, as before.
        }
    }

    private companion object {
        /** The most the server's kept answers take on the phone; OkHttp drops the
         * least recently used beyond it (0068) */
        const val ANSWERS_BYTES = 32L shl 20
    }

    // Banners are hotlinked from the sources (spec §6). Coil caches them on the
    // phone the way a browser would; nothing is stored on the server.
    override fun newImageLoader(context: PlatformContext): ImageLoader =
        ImageLoader.Builder(context)
            .components { add(OkHttpNetworkFetcherFactory(callFactory = { client })) }
            .build()
}
