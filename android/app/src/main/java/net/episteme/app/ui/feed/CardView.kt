package net.episteme.app.ui.feed

import net.episteme.app.ui.feedback.FeedbackControls
import net.episteme.app.ui.feedback.TopicChips

import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.ExperimentalFoundationApi
import androidx.compose.foundation.clickable
import androidx.compose.foundation.combinedClickable
import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.FlowRow
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.aspectRatio
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.outlined.Verified
import androidx.compose.material3.Card
import androidx.compose.material3.CardDefaults
import androidx.compose.material3.Icon
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.runtime.remember
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.layout.Layout
import androidx.compose.ui.text.SpanStyle
import androidx.compose.ui.text.TextLayoutResult
import androidx.compose.ui.text.buildAnnotatedString
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.withStyle
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import coil3.compose.AsyncImage
import net.episteme.app.data.Card
import net.episteme.app.data.Check
import net.episteme.app.ui.formatAt
import net.episteme.app.ui.theme.Palette

private val SHAPE = RoundedCornerShape(12.dp)

/** One feed card. On a phone held upright the picture sits above the text,
 * the web's rule for a window taller than it is wide (0052). Without
 * [onToggle] it has no feedback controls, as in the launcher panel (0062).
 * The panel also passes [onLongPress], and a [body] that replaces the summary
 * and its show-more control, because there a tap expands the card instead. */
@OptIn(ExperimentalFoundationApi::class)
@Composable
fun CardView(
    card: Card,
    onOpen: () -> Unit,
    modifier: Modifier = Modifier,
    onLongPress: (() -> Unit)? = null,
    body: (@Composable () -> Unit)? = null,
    onToggle: ((String) -> Unit)? = null,
    onTopic: (slug: String, kind: String) -> Unit = { _, _ -> },
) {
    val border = when (card.kind) {
        "article" -> Palette.articleBorder
        else -> Palette.border
    }
    // Card's own onClick has no long press, so the panel's card is a plain Card
    // under a combinedClickable, clipped first so the ripple keeps the corners.
    val clicks = if (onLongPress == null) Modifier.clickable(onClick = onOpen)
    else Modifier.combinedClickable(onClick = onOpen, onLongClick = onLongPress)
    Card(
        modifier = modifier.fillMaxWidth().clip(SHAPE).then(clicks),
        shape = SHAPE,
        // Explicit, because `contentColorFor(cardBg)` matches `surfaceVariant`
        // first and would hand every card the muted colour.
        colors = CardDefaults.cardColors(containerColor = Palette.cardBg, contentColor = Palette.text),
        border = BorderStroke(1.dp, border),
    ) {
        Banner(card.banner)
        Column(Modifier.padding(horizontal = 16.dp, vertical = 12.dp)) {
            Meta(card)
            Spacer(Modifier.size(6.dp))
            Text(
                card.title,
                style = MaterialTheme.typography.titleLarge,
                fontWeight = FontWeight.SemiBold,
            )
            if (body != null) body() else card.summary?.let { Summary(it) }
            card.check?.let { CheckLine(it, Modifier.padding(top = 8.dp)) }
            if (card.topics.isNotEmpty()) {
                Spacer(Modifier.size(8.dp))
                TopicChips(card.topics)
            }
            if (onToggle != null) FeedbackControls(card.feedback, onToggle, onTopic)
        }
    }
}

@Composable
private fun Banner(url: String?) {
    if (url == null) return
    // Link rot is accepted (spec §6): a picture that fails to load takes its
    // space with it, as `onerror` does on the web.
    var failed by remember(url) { mutableStateOf(false) }
    if (failed) return
    AsyncImage(
        model = url,
        contentDescription = null,
        contentScale = ContentScale.Crop,
        onError = { failed = true },
        modifier = Modifier
            .fillMaxWidth()
            .aspectRatio(16f / 9f)
            .background(Palette.bannerBg),
    )
}

@Composable
private fun Meta(card: Card) {
    val parts = buildList {
        when (card.kind) {
            "article" -> {
                add("Episteme")
                if (card.readingTimeMinutes != null) add("${card.readingTimeMinutes} min · ${card.difficulty ?: ""}".trimEnd(' ', '·'))
            }
            "aggregate" -> {
                card.sourceName?.let(::add)
                if (card.moreItems > 0) add("+${card.moreItems} more")
            }
            "filed" -> {
                card.sourceName?.let(::add)
                if (card.moreItems > 0) add("+${card.moreItems} more")
            }
        }
        formatAt(card.at).takeIf { it.isNotEmpty() }?.let(::add)
    }
    val (label, color) = when (card.kind) {
        "article" -> "Article" to Palette.accent
        "aggregate" -> "Aggregated" to Palette.muted
        "filed" -> (card.correspondent ?: "Filed") to Palette.filed
        else -> card.kind to Palette.muted
    }
    // Wraps rather than ellipsizes, as `.card-meta` does: on a phone the time is
    // the part that would be cut.
    FlowRow(
        horizontalArrangement = Arrangement.spacedBy(8.dp),
        itemVerticalAlignment = Alignment.CenterVertically,
    ) {
        Text(label, color = color, style = MaterialTheme.typography.labelMedium, fontWeight = FontWeight.SemiBold)
        // Where the story is filed (0066). Words here, not a link: a tap on the
        // card opens the post, and the section bar is how a section is chosen.
        card.categoryLabel?.let { Text(it, color = Palette.neutralFg, style = MaterialTheme.typography.labelMedium) }
        parts.forEach { Text(it, color = Palette.muted, style = MaterialTheme.typography.labelMedium) }
    }
}

/** The colour a verdict wears, the web's `--verdict` per `.card-check--*`. */
fun verdictColor(verdict: String): Color = when (verdict) {
    "corroborated", "primary" -> Palette.ok
    "disputed" -> Palette.warn
    "false", "rejected" -> Palette.badFg
    else -> Palette.neutralFg
}

/** The fact check's verdict and its note (0066), at most [maxLines] lines: two on
 * a card, the whole note on the article. */
@Composable
fun CheckLine(check: Check, modifier: Modifier = Modifier, maxLines: Int = 2) {
    val color = verdictColor(check.verdict)
    Row(modifier, verticalAlignment = Alignment.Top, horizontalArrangement = Arrangement.spacedBy(6.dp)) {
        Icon(
            Icons.Outlined.Verified,
            contentDescription = null,
            tint = color,
            modifier = Modifier.size(16.dp).padding(top = 2.dp),
        )
        Text(
            buildAnnotatedString {
                withStyle(SpanStyle(color = color, fontWeight = FontWeight.Bold)) { append(check.label) }
                check.note?.let { append(" · "); append(it) }
            },
            style = MaterialTheme.typography.bodySmall,
            color = Palette.muted,
            maxLines = maxLines,
            overflow = TextOverflow.Ellipsis,
        )
    }
}

/** The summary, clamped, with a control to read the rest. Whether the control
 * shows is measured from the laid-out text, never assumed from a length.
 *
 * The decision is made inside one measure pass. Kept as state, it took a second
 * composition one frame after each card scrolled into view, and the card grew
 * under the list when the control appeared. */
@Composable
private fun Summary(text: String) {
    var expanded by rememberSaveable { mutableStateOf(false) }
    // Written by the Text's measure and read by the Layout's, in that order, so
    // nothing has to be recomposed to carry it.
    val overflow = remember { Overflow() }
    Spacer(Modifier.size(6.dp))
    Layout(
        content = {
            SummaryText(text, clamped = !expanded, onTextLayout = { overflow.clamped = it.hasVisualOverflow })
            TextButton(onClick = { expanded = !expanded }, contentPadding = PaddingValues(0.dp)) {
                Text(if (expanded) "Show less" else "Show more", style = MaterialTheme.typography.labelMedium)
            }
        },
    ) { (body, control), constraints ->
        val loose = constraints.copy(minWidth = 0, minHeight = 0)
        val b = body.measure(loose)
        val c = if (expanded || overflow.clamped) control.measure(loose) else null
        layout(maxOf(b.width, c?.width ?: 0), b.height + (c?.height ?: 0)) {
            b.place(0, 0)
            c?.place(0, b.height)
        }
    }
}

/** The summary's text alone, clamped to four lines or whole. */
@Composable
fun SummaryText(text: String, clamped: Boolean, onTextLayout: (TextLayoutResult) -> Unit = {}) {
    Text(
        text,
        style = MaterialTheme.typography.bodyMedium,
        color = Palette.text.copy(alpha = 0.85f),
        maxLines = if (clamped) 4 else Int.MAX_VALUE,
        overflow = TextOverflow.Ellipsis,
        onTextLayout = onTextLayout,
    )
}

private class Overflow {
    var clamped = false
}
