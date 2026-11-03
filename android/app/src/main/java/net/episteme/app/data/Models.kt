package net.episteme.app.data

import kotlinx.serialization.Serializable

// The server's JSON, field for field. A Card is `web/cards.py:Card` (0061):
// the server decides what a card shows, and this app only draws it.

@Serializable
data class FeedPage(
    val cards: List<Card>,
    val nextCursor: Cursor? = null,
)

/** The last card's `(rank, id)`. `at` stays a string: it is a float the server
 * printed with `repr`, and round-tripping it through a Double could move it. */
@Serializable
data class Cursor(val at: String, val id: Long)

@Serializable
data class Card(
    val postId: Long,
    val kind: String,
    val destination: String,
    val title: String,
    val summary: String? = null,
    val banner: String? = null,
    val at: String? = null,
    val topics: List<String> = emptyList(),
    val sourceName: String? = null,
    val moreItems: Int = 0,
    val correspondent: String? = null,
    val readingTimeMinutes: Int? = null,
    val difficulty: String? = null,
    /** Where the story is filed (0066): a leaf slug such as `technology/ai`. */
    val category: String? = null,
    val categoryLabel: String? = null,
    /** The fact check's verdict; null on a filed post and on one never checked. */
    val check: Check? = null,
    val feedback: CardFeedback,
)

/** `web/cards.py:Check`. [label] is the server's word for [verdict]. */
@Serializable
data class Check(
    val verdict: String,
    val label: String,
    val note: String? = null,
    val evidence: List<Evidence> = emptyList(),
)

/** A page the verdict rests on, fetched by the check and kept by code (0007). */
@Serializable
data class Evidence(val title: String, val url: String, val outlet: String = "")

/** `/api/categories`: one section and its sub-sections, whose slugs are what
 * `/api/feed?category=` takes. */
@Serializable
data class FeedSection(val slug: String, val label: String, val subs: List<SubSection> = emptyList())

@Serializable
data class SubSection(val slug: String, val label: String)

/** Each recorded signal carries the event id that undoes it. */
@Serializable
data class CardFeedback(
    val signals: Map<String, Long> = emptyMap(),
    val topics: List<TopicSignal> = emptyList(),
)

@Serializable
data class TopicSignal(
    val label: String,
    val slug: String,
    val more: Long? = null,
    val less: Long? = null,
)

/** `/api/posts/{id}`. Sections stay raw JSON here and are read one at a time
 * by [net.episteme.app.ui.article.sectionOf], so a section type added on the
 * server shows as unsupported instead of failing the whole article. */
@Serializable
data class Post(
    val id: Long,
    val kind: String,
    val title: String? = null,
    val summary: String? = null,
    val href: String? = null,
    val bannerUrl: String? = null,
    val difficulty: String? = null,
    val topics: List<String> = emptyList(),
    val readingTimeMinutes: Int? = null,
    val generatedAt: String? = null,
    val modelUsed: String? = null,
    val sections: List<kotlinx.serialization.json.JsonObject> = emptyList(),
    /** Whose text an aggregate's inlined page is (0066); empty on an article. */
    val outlets: List<String> = emptyList(),
    val check: Check? = null,
    val category: String? = null,
    val categoryLabel: String? = null,
)

/** `/api/voices`: what the web's narration controls read. */
@Serializable
data class Voices(
    val configured: Boolean,
    val defaultVoice: String? = null,
    val voices: List<Voice> = emptyList(),
)

@Serializable
data class Voice(val id: String, val label: String)

@Serializable
data class NextPost(val nextId: Long? = null)

/** `/api/glance`: one entry per enabled correspondent (0062). With [json] the
 * panel draws `/c/<slug>/glance.json`; without it, `/glance/<slug>` in a WebView. */
@Serializable
data class GlanceEntry(val slug: String, val label: String, val json: Boolean = false)

/** `correspondents/glance.py:GlanceBlock`, field for field. */
@Serializable
data class GlanceBlock(
    val heading: String? = null,
    val href: String? = null,
    val groups: List<GlanceGroup> = emptyList(),
    val empty: String? = null,
)

@Serializable
data class GlanceGroup(val name: String, val lines: List<GlanceLine> = emptyList())

@Serializable
data class GlanceLine(val text: String, val label: Boolean = false)

/** `POST /api/push/endpoints` (0064): the connector's endpoint and RFC 8291 keys. */
@Serializable
data class PushRegistration(val url: String, val p256dh: String, val auth: String)

/** One push as `notify.payload` writes it. `kind` is the notification channel;
 * `path` is where a tap goes, routed like a link, and null opens the feed. */
@Serializable
data class PushNotice(
    val kind: String,
    val title: String,
    val message: String,
    val priority: Int = 3,
    val path: String? = null,
)
