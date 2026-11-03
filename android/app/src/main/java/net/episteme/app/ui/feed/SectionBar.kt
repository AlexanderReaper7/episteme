package net.episteme.app.ui.feed

import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.lazy.LazyRow
import androidx.compose.foundation.lazy.items
import androidx.compose.material3.FilterChip
import androidx.compose.material3.FilterChipDefaults
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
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
        sectionRows(sections, category).forEach { row ->
            LazyRow(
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
        }
    }
}
