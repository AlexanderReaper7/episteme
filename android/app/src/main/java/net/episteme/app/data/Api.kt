package net.episteme.app.data

import java.io.IOException
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.collectLatest
import kotlinx.coroutines.flow.MutableSharedFlow
import kotlinx.coroutines.flow.SharedFlow
import kotlinx.coroutines.flow.asSharedFlow
import kotlinx.coroutines.withContext
import kotlinx.serialization.ExperimentalSerializationApi
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonNamingStrategy
import okhttp3.CacheControl
import okhttp3.HttpUrl
import okhttp3.HttpUrl.Companion.toHttpUrl
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.RequestBody.Companion.toRequestBody

class ApiError(message: String) : Exception(message)

/** What one post's controls now show, after a tap anywhere in the app. */
data class FeedbackChange(val postId: Long, val feedback: CardFeedback)

/** The server's JSON API. [client] keeps the server's answers and shows them when
 * it gives none, by [kept] (0068). */
class Api(baseUrl: String, val client: OkHttpClient, private val kept: KeptAnswers = KeptAnswers()) {
    val base: HttpUrl = baseUrl.toHttpUrl()

    /** When the oldest kept answer the screens show was fetched, while the server
     * has not answered since; null while everything shown is its latest (0068). */
    val staleSince: StateFlow<Long?> get() = kept.staleSince

    /** The server answered after kept answers were shown: a screen fetches again. */
    val back: SharedFlow<Unit> get() = kept.back

    /** While the screens show kept answers, asks the server every few seconds
     * whether it answers again, until it does; for as long as the caller runs it. */
    suspend fun watchServer() {
        kept.staleSince.collectLatest { since ->
            if (since == null) return@collectLatest
            while (true) {
                delay(KeptAnswers.PROBE_MS)
                probe()
            }
        }
    }

    /** `/health`, past the cache: an answer clears [staleSince]. */
    private suspend fun probe() = withContext(Dispatchers.IO) {
        val request = Request.Builder().url(url("health")).cacheControl(CacheControl.FORCE_NETWORK).build()
        try {
            client.newCall(request).execute().close()
        } catch (_: IOException) {
        }
    }

    @OptIn(ExperimentalSerializationApi::class)
    val json = Json {
        namingStrategy = JsonNamingStrategy.SnakeCase
        // The server adds fields; an app built before one must keep parsing.
        ignoreUnknownKeys = true
    }

    /** An absolute URL for a server path such as a card's `/post/12`. */
    fun resolve(path: String): HttpUrl = base.resolve(path) ?: throw ApiError("Bad path $path")

    /** One page of the ranked feed, or of one section of it when [category] is
     * a leaf slug from [categories] (0066). */
    suspend fun feed(cursor: Cursor?, category: String? = null): FeedPage = get(
        url("api", "feed") {
            if (cursor != null) {
                addQueryParameter("cursor_at", cursor.at)
                addQueryParameter("cursor_id", cursor.id.toString())
            }
            if (category != null) addQueryParameter("category", category)
        },
    )

    suspend fun categories(): List<FeedSection> = get(url("api", "categories"))

    suspend fun post(postId: Long): Post = get(url("api", "posts", postId.toString()))

    suspend fun glance(): List<GlanceEntry> = get(url("api", "glance"))

    suspend fun glanceBlock(slug: String): GlanceBlock = get(url("c", slug, "glance.json"))

    suspend fun voices(): Voices = get(url("api", "voices"))

    /** The article after this one, in the order continuous narration plays them. */
    suspend fun nextArticle(postId: Long): Long? =
        get<NextPost>(url("api", "posts", postId.toString(), "next")).nextId

    /** Cached audio is served with Range support; otherwise the server synthesizes
     * live and tees to its cache, so the first play of a post is billed by Fish. */
    fun audioUrl(postId: Long, voice: String): String =
        url("api", "posts", postId.toString(), "audio", "stream") { addQueryParameter("voice", voice) }.toString()

    suspend fun cardFeedback(postId: Long): CardFeedback =
        get(url("api", "posts", postId.toString(), "feedback"))

    private val _feedbackChanges = MutableSharedFlow<FeedbackChange>(extraBufferCapacity = 16)

    /** Every recorded change to a post's feedback, from the feed or the article,
     * so a card the reader comes back to shows what was recorded meanwhile. */
    val feedbackChanges: SharedFlow<FeedbackChange> = _feedbackChanges.asSharedFlow()

    /** Record or undo one signal, then re-read what was recorded: the controls
     * show the database, never a guess, as `_feedback.html` swaps itself back in. */
    suspend fun toggleSignal(postId: Long, current: CardFeedback, kind: String): CardFeedback {
        val existing = current.signals[kind]
        if (existing != null) undo(existing) else record(kind, postId)
        return reread(postId)
    }

    /** A topic chip: a second tap undoes the event the first one recorded. */
    suspend fun toggleTopic(postId: Long, current: CardFeedback, slug: String, kind: String): CardFeedback {
        val topic = current.topics.first { it.slug == slug }
        val existing = topic.more ?: topic.less
        if (existing != null) undo(existing) else record(kind, postId, topic = slug)
        return reread(postId)
    }

    private suspend fun reread(postId: Long): CardFeedback =
        cardFeedback(postId).also { _feedbackChanges.emit(FeedbackChange(postId, it)) }

    private suspend fun record(kind: String, postId: Long, topic: String? = null) {
        send(
            "POST",
            url("api", "feedback") {
                addQueryParameter("kind", kind)
                addQueryParameter("post_id", postId.toString())
                if (topic != null) addQueryParameter("topic", topic)
            },
        )
    }

    private suspend fun undo(feedbackId: Long) {
        send("DELETE", url("api", "feedback", feedbackId.toString()))
    }

    /** Hand the server this device's UnifiedPush endpoint and the keys every
     * push to it is encrypted with (0064). A repeat of the same URL replaces the keys. */
    suspend fun registerPush(endpoint: String, p256dh: String, auth: String) {
        val body = json.encodeToString(PushRegistration(endpoint, p256dh, auth))
        send("POST", url("api", "push", "endpoints"), body)
    }

    /** Forget an endpoint the distributor took back. Idempotent on the server. */
    suspend fun unregisterPush(endpoint: String) {
        send("DELETE", url("api", "push", "endpoints") { addQueryParameter("url", endpoint) })
    }

    private fun url(vararg segments: String, query: HttpUrl.Builder.() -> Unit = {}): HttpUrl =
        base.newBuilder().apply {
            segments.forEach { addPathSegment(it) }
            query()
        }.build()

    private suspend inline fun <reified T> get(url: HttpUrl): T {
        val body = send("GET", url)
        return json.decodeFromString(body)
    }

    private suspend fun send(method: String, url: HttpUrl, jsonBody: String? = null): String = withContext(Dispatchers.IO) {
        val body = when {
            jsonBody != null -> jsonBody.toRequestBody("application/json".toMediaType())
            method == "POST" -> ByteArray(0).toRequestBody()
            else -> null
        }
        val request = Request.Builder().url(url).method(method, body).build()
        client.newCall(request).execute().use { response ->
            val text = response.body.string()
            if (!response.isSuccessful) throw ApiError("${response.code} from ${url.encodedPath}")
            text
        }
    }
}
