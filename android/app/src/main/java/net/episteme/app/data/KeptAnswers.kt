package net.episteme.app.data

import java.io.IOException
import kotlinx.coroutines.flow.MutableSharedFlow
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.SharedFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asSharedFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.getAndUpdate
import kotlinx.coroutines.flow.update
import okhttp3.CacheControl
import okhttp3.Interceptor
import okhttp3.Request
import okhttp3.Response
import okhttp3.ResponseBody.Companion.toResponseBody

/**
 * The server's last answer to each read, shown when the server gives none (0068).
 * OkHttp's cache keeps the answers on the phone; this decides when one shows
 * instead of the server's, and whether what the screens show is old.
 *
 * A read asks the server first. No connection, a connection cut, or a gateway's
 * 502 to 504 in front of a server that is down, and the kept answer shows. For
 * [OFFLINE_MS] after a call got no answer, a read shows its kept answer without
 * asking. A request that refuses the cache (`no-cache`, as the probe's) always
 * goes to the server.
 */
class KeptAnswers(private val clock: () -> Long = System::currentTimeMillis) : Interceptor {
    private val _staleSince = MutableStateFlow<Long?>(null)

    /** When the oldest kept answer shown was fetched, while the server has not
     * answered since; null while everything shown is the server's latest. */
    val staleSince: StateFlow<Long?> = _staleSince.asStateFlow()

    private val _back = MutableSharedFlow<Unit>(extraBufferCapacity = 1)

    /** The server answered after kept answers were shown: each screen fetches again. */
    val back: SharedFlow<Unit> = _back.asSharedFlow()

    @Volatile private var failedAt: Long? = null

    override fun intercept(chain: Interceptor.Chain): Response {
        val request = chain.request()
        val cc = request.cacheControl
        val keepable = request.method == "GET" && !cc.noCache && !cc.noStore && !cc.onlyIfCached
        if (keepable && offline()) kept(chain, request)?.let { return it }
        val response = try {
            chain.proceed(request)
        } catch (e: IOException) {
            failedAt = clock()
            if (keepable) kept(chain, request)?.let { return it }
            throw e
        }
        if (response.code in 502..504) {
            failedAt = clock()
            if (!keepable) return response
            // Closed before the cache is asked, as OkHttp requires; a gateway's
            // page is small, and is what the caller gets when nothing is kept
            val type = response.body.contentType()
            val page = response.use { it.body.bytes() }
            return kept(chain, request) ?: response.newBuilder().body(page.toResponseBody(type)).build()
        }
        answered()
        return response
    }

    private fun offline(): Boolean = failedAt?.let { clock() - it < OFFLINE_MS } ?: false

    /** The kept answer to [request], now shown, or null when none is kept. */
    private fun kept(chain: Interceptor.Chain, request: Request): Response? {
        val cached = try {
            chain.proceed(request.newBuilder().cacheControl(CacheControl.FORCE_CACHE).build())
        } catch (_: IOException) {
            return null
        }
        // OkHttp answers a miss with its own 504, "Unsatisfiable Request (only-if-cached)"
        if (cached.cacheResponse == null) {
            cached.close()
            return null
        }
        val at = cached.receivedResponseAtMillis
        _staleSince.update { since -> since?.let { minOf(it, at) } ?: at }
        return cached
    }

    private fun answered() {
        failedAt = null
        if (_staleSince.getAndUpdate { null } != null) _back.tryEmit(Unit)
    }

    companion object {
        /** How long after a call got no answer the reads show their kept answers
         * at once. The probe, every [PROBE_MS] while they show, keeps it renewed. */
        const val OFFLINE_MS = 30_000L

        /** How often the app asks whether the server answers again, while the
         * screens show kept answers */
        const val PROBE_MS = 5_000L
    }
}
