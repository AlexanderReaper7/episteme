package net.episteme.app.ui.feed

import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.lazy.LazyRow
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.lazy.rememberLazyListState
import androidx.compose.material3.FilterChip
import androidx.compose.material3.FilterChipDefaults
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.key
import androidx.compose.runtime.snapshotFlow
import kotlinx.coroutines.flow.first
import androidx.compose.ui.Modifier
import androidx.compose.ui.unit.dp
import net.episteme.app.data.FeedSection
import net.episteme.app.ui.theme.Palette

/** One chip of the bar: what it says, the slug it selects, and whether it is lit. */
data class SectionChip(val label: String, val category: String?, val selected: Boolean)

/** The chips the web's `_category_nav` draws (0066): All and every section, and
 * under a chosen section a second row with its sub-sections. A section is lit
 * while one of its sub-sections is chosen. */
fun sectionRows(sections: List<FeedSection>, category: String?): List<List<SectionChip>> {
    val current = category?.substringBefore('/')
    val top = listOf(SectionChip("All", null, category == null)) +
        sections.map { SectionChip(it.label, it.slug, it.slug == current) }
    val section = sections.firstOrNull { it.slug == current } ?: return listOf(top)
    if (section.subs.isEmpty()) return listOf(top)
    val subs = listOf(SectionChip("All ${section.label}", section.slug, category == section.slug)) +
        section.subs.map { SectionChip(it.label, it.slug, it.slug == category) }
    return listOf(top, subs)
}

/** What a swipe across the feed steps through: the bar's top row, All and then each
 * section. A sub-section is reached by a tap, and swiping away from one leaves its
 * section for the neighbouring one. */
fun sectionPages(sections: List<FeedSection>): List<String?> = listOf(null) + sections.map { it.slug }

/** The page of [sectionPages] that [category] is on: a sub-section is on its section's. */
fun pageOf(sections: List<FeedSection>, category: String?): Int =
    sections.indexOfFirst { it.slug == category?.substringBefore('/') } + 1

/** "Technology › AI" for `technology/ai`, as `categories.label` writes it. */
fun categoryLabel(sections: List<FeedSection>, category: String): String {
    val section = sections.firstOrNull { it.slug == category.substringBefore('/') } ?: return category
    val sub = section.subs.firstOrNull { it.slug == category } ?: return section.label
    return "${section.label} › ${sub.label}"
}

@Composable
fun SectionBar(sections: List<FeedSection>, category: String?, select: (String?) -> Unit, modifier: Modifier = Modifier) {
    if (sections.isEmpty()) return
    Column(modifier) {
        // Keyed by the row's first chip, so a sub-section row does not inherit the
        // scroll of the last section's.
        sectionRows(sections, category).forEach { row -> key(row.first().category) {
            val rowState = rememberLazyListState()
            // A swipe across the feed can light a chip that is off screen.
            val lit = row.indexOfFirst { it.selected }
            LaunchedEffect(lit) {
                if (lit < 0) return@LaunchedEffect
                // The first layout, on a return from an article: until then nothing
                // is visible, and the restored row already shows the lit chip.
                val info = snapshotFlow { rowState.layoutInfo }.first { it.visibleItemsInfo.isNotEmpty() }
                val chip = info.visibleItemsInfo.firstOrNull { it.index == lit }
                val whole = chip != null && chip.offset >= info.viewportStartOffset && chip.offset + chip.size <= info.viewportEndOffset
                // One chip before it stays in view, to show which way the row goes on.
                if (!whole) rowState.animateScrollToItem((lit - 1).coerceAtLeast(0))
            }
            LazyRow(
                state = rowState,
                contentPadding = PaddingValues(horizontal = 12.dp),
                horizontalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                items(row, key = { it.category ?: "" }) { chip ->
                    FilterChip(
                        selected = chip.selected,
                        onClick = { select(chip.category) },
                        label = { Text(chip.label) },
                        colors = FilterChipDefaults.filterChipColors(
                            containerColor = Palette.bg,
                            labelColor = Palette.muted,
                            selectedContainerColor = Palette.bg,
                            selectedLabelColor = Palette.accent,
                        ),
                        border = BorderStroke(1.dp, if (chip.selected) Palette.accent.copy(alpha = 0.45f) else Palette.border),
                    )
                }
            }
        } }
    }
}
