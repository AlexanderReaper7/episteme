package net.episteme.app.ui.feed

import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonNamingStrategy
import net.episteme.app.data.Card
import net.episteme.app.data.FeedSection
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test

class SectionBarTest {
    // The same configuration as `Api.json`.
    private val json = Json {
        namingStrategy = JsonNamingStrategy.SnakeCase
        ignoreUnknownKeys = true
    }

    // `/api/categories`, abridged.
    private val sections: List<FeedSection> = json.decodeFromString(
        """[{"slug":"sweden","label":"Sweden","subs":[]},
            {"slug":"technology","label":"Technology","subs":[
              {"slug":"technology/ai","label":"AI"},{"slug":"technology/hardware","label":"Hardware"}]}]""",
    )

    @Test fun `the whole feed lights All and has one row`() {
        val rows = sectionRows(sections, null)
        assertEquals(1, rows.size)
        assertEquals(listOf("All", "Sweden", "Technology"), rows[0].map { it.label })
        assertEquals(listOf(true, false, false), rows[0].map { it.selected })
    }

    @Test fun `a sub-section lights its section and itself`() {
        val (top, subs) = sectionRows(sections, "technology/ai")
        assertEquals(listOf(false, false, true), top.map { it.selected })
        assertEquals(listOf("All Technology", "AI", "Hardware"), subs.map { it.label })
        assertEquals(listOf(false, true, false), subs.map { it.selected })
        assertEquals("technology", subs[0].category)
    }

    @Test fun `a section without sub-sections has no second row`() {
        assertEquals(1, sectionRows(sections, "sweden").size)
    }

    @Test fun `a swipe steps through the top row, whatever is selected`() {
        for (category in listOf(null, "sweden", "technology", "technology/ai")) {
            assertEquals(sectionRows(sections, category)[0].map { it.category }, sectionPages(sections))
        }
    }

    @Test fun `a sub-section is on its section's page`() {
        assertEquals(0, pageOf(sections, null))
        assertEquals(1, pageOf(sections, "sweden"))
        assertEquals(2, pageOf(sections, "technology"))
        assertEquals(2, pageOf(sections, "technology/ai"))
        assertEquals("technology", sectionPages(sections)[pageOf(sections, "technology/ai")])
    }

    @Test fun `a label reads as the server writes it`() {
        assertEquals("Technology › AI", categoryLabel(sections, "technology/ai"))
        assertEquals("Sweden", categoryLabel(sections, "sweden"))
    }

    @Test fun `a card carries its verdict and section from the feed JSON`() {
        val card: Card = json.decodeFromString(
            """{"post_id":1,"kind":"aggregate","destination":"/post/1","title":"t",
                "category":"technology/ai","category_label":"Technology › AI",
                "check":{"verdict":"disputed","label":"Disputed","note":"n",
                         "evidence":[{"title":"Release","url":"https://x.example/r","outlet":"x.example"}]},
                "feedback":{}}""",
        )
        assertEquals("disputed", card.check?.verdict)
        assertEquals("https://x.example/r", card.check?.evidence?.single()?.url)
        assertEquals("Technology › AI", card.categoryLabel)
    }

    @Test fun `a card from before the check parses with no verdict`() {
        val card: Card = json.decodeFromString(
            """{"post_id":1,"kind":"filed","destination":"/c/m","title":"t","feedback":{}}""",
        )
        assertNull(card.check)
        assertNull(card.category)
    }
}
