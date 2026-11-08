package net.episteme.app.data

import java.io.IOException
import java.net.InetAddress
import java.net.ServerSocket
import java.net.Socket
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicInteger
import kotlin.concurrent.thread
import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.launch
import kotlinx.coroutines.test.UnconfinedTestDispatcher
import kotlinx.coroutines.test.runTest
import okhttp3.Cache
import okhttp3.CacheControl
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.RequestBody.Companion.toRequestBody
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertThrows
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder

/** A server on a local port that answers each request with [status] and [body],
 * or with nothing while [silent], and counts what it was asked. */
private class Server : AutoCloseable {
    private val socket = ServerSocket(0, 50, InetAddress.getLoopbackAddress())
    val url = "http://127.0.0.1:${socket.localPort}"
    val asked = AtomicInteger()

    @Volatile var status = 200

    @Volatile var body = "one"

    @Volatile var silent = false

    init {
        thread(isDaemon = true) {
            while (true) {
                val s = try { socket.accept() } catch (_: IOException) { break }
                thread(isDaemon = true) { s.use(::answer) }
            }
        }
    }

    private fun answer(s: Socket) {
        val input = s.getInputStream().bufferedReader()
        while (input.readLine()?.isNotEmpty() == true) Unit
        asked.incrementAndGet()
        if (silent) {
            Thread.sleep(3_000)
            return
        }
        val bytes = body.toByteArray()
        val head = "HTTP/1.1 $status Status\r\nContent-Length: ${bytes.size}\r\nConnection: close\r\n\r\n"
        s.getOutputStream().apply { write(head.toByteArray() + bytes); flush() }
    }

    override fun close() = socket.close()
}

@OptIn(ExperimentalCoroutinesApi::class)
class KeptAnswersTest {
    @get:Rule val dir = TemporaryFolder()

    private var now = 1_000_000L
    private val kept = KeptAnswers { now }
    private val server = Server()
    private val client by lazy {
        OkHttpClient.Builder()
            .cache(Cache(dir.root, 1L shl 20))
            .addInterceptor(kept)
            .readTimeout(1, TimeUnit.SECONDS)
            .build()
    }

    @After fun stop() = server.close()

    private fun get(path: String, cacheControl: CacheControl? = null): Pair<Int, String> {
        val request = Request.Builder().url(server.url + path).apply { cacheControl?.let(::cacheControl) }.build()
        return client.newCall(request).execute().use { it.code to it.body.string() }
    }

    private fun post(path: String) =
        client.newCall(Request.Builder().url(server.url + path).post(ByteArray(0).toRequestBody()).build()).execute().close()

    @Test
    fun a_kept_answer_shows_when_the_server_is_gone_and_says_when_it_was_fetched() {
        val before = System.currentTimeMillis()
        assertEquals(200 to "one", get("/feed"))
        val after = System.currentTimeMillis()
        assertNull(kept.staleSince.value)
        server.close()
        assertEquals(200 to "one", get("/feed"))
        val since = kept.staleSince.value!!
        assertTrue("$since", since in before..after)
        // A read never answered before, and a change, fail as before
        assertThrows(IOException::class.java) { get("/never") }
        assertThrows(IOException::class.java) { post("/feedback") }
    }

    @Test
    fun a_gateway_error_shows_the_kept_answer_and_for_a_while_the_server_is_not_asked() {
        get("/feed")
        server.status = 503
        server.body = "down"
        assertEquals(200 to "one", get("/feed"))
        assertEquals(2, server.asked.get())
        // Within the window, at once
        now += KeptAnswers.OFFLINE_MS - 1
        assertEquals(200 to "one", get("/feed"))
        assertEquals(2, server.asked.get())
        // Past it, the server first again
        now += 2
        assertEquals(200 to "one", get("/feed"))
        assertEquals(3, server.asked.get())
        // A silent server: the read timeout, then the kept answer
        server.silent = true
        now += KeptAnswers.OFFLINE_MS
        assertEquals(200 to "one", get("/feed"))
        assertEquals(4, server.asked.get())
    }

    @Test
    fun a_refusal_is_the_servers_answer_and_ends_the_stale_answers() {
        get("/feed")
        server.status = 503
        get("/feed")
        assertTrue(kept.staleSince.value != null)
        now += KeptAnswers.OFFLINE_MS
        server.status = 404
        server.body = "gone"
        assertEquals(404 to "gone", get("/feed"))
        assertNull(kept.staleSince.value)
    }

    @Test
    fun the_probe_goes_past_the_kept_answers_and_its_answer_brings_the_screens_back() = runTest {
        val back = mutableListOf<Unit>()
        val listening = launch(UnconfinedTestDispatcher(testScheduler)) { kept.back.collect { back.add(it) } }
        get("/feed")
        server.status = 503
        server.body = "down"
        get("/feed")
        // Inside the window the probe still asks, and is told the truth
        assertEquals(503 to "down", get("/health", CacheControl.FORCE_NETWORK))
        assertTrue(kept.staleSince.value != null)
        assertEquals(emptyList<Unit>(), back)
        server.status = 200
        server.body = "ok"
        assertEquals(200 to "ok", get("/health", CacheControl.FORCE_NETWORK))
        assertNull(kept.staleSince.value)
        assertEquals(listOf(Unit), back)
        // Then the reads are the server's again, and say nothing more
        server.body = "two"
        assertEquals(200 to "two", get("/feed"))
        assertEquals(listOf(Unit), back)
        listening.cancel()
    }
}
