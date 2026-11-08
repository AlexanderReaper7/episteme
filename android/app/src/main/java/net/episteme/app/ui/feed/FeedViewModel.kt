package net.episteme.app.ui.feed

import androidx.lifecycle.ViewModel
import androidx.lifecycle.viewModelScope
import kotlinx.coroutines.Job
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.update
import kotlinx.coroutines.launch
import net.episteme.app.data.Api
import net.episteme.app.data.Card
import net.episteme.app.data.Cursor
import net.episteme.app.data.FeedSection

data class FeedState(
    /** The section bar (0066), empty until `/api/categories` answers. */
    val sections: List<FeedSection> = emptyList(),
    /** The leaf slug the feed is narrowed to; null is the whole feed. */
    val category: String? = null,
    val cards: List<Card> = emptyList(),
    val next: Cursor? = null,
    val endReached: Boolean = false,
    val loading: Boolean = false,
    val refreshing: Boolean = false,
    val error: String? = null,
)

class FeedViewModel(private val api: Api) : ViewModel() {
    private val _state = MutableStateFlow(FeedState())
    val state: StateFlow<FeedState> = _state.asStateFlow()
    private var loadJob: Job? = null

    init {
        load(reset = true)
        loadSections()
        // The server answers again after the feed showed what the phone kept (0068)
        viewModelScope.launch {
            api.back.collect {
                load(reset = true)
                loadSections()
            }
        }
    }

    private fun loadSections() {
        viewModelScope.launch {
            // The bar is navigation, not content: a feed that loads without it is
            // still the feed, so a failure here leaves the bar out and says nothing.
            runCatching { api.categories() }.onSuccess { sections -> _state.update { it.copy(sections = sections) } }
        }
    }

    fun refresh() = load(reset = true)

    /** Narrow the feed to one section or sub-section, or widen it back with null. */
    fun select(category: String?) {
        if (category == _state.value.category) return
        _state.update { it.copy(category = category, cards = emptyList(), next = null, endReached = false, error = null) }
        load(reset = true)
    }

    fun loadMore() {
        val s = _state.value
        if (s.loading || s.endReached || s.error != null) return
        load(reset = false)
    }

    private fun load(reset: Boolean) {
        if (reset) loadJob?.cancel() else if (loadJob?.isActive == true) return
        loadJob = viewModelScope.launch {
            _state.update { it.copy(loading = true, refreshing = reset && it.cards.isNotEmpty(), error = null) }
            try {
                val page = api.feed(if (reset) null else _state.value.next, _state.value.category)
                _state.update { s ->
                    // New feedback rescores posts, and a rescored post can move
                    // across the cursor and come back on a later page (web/app.py,
                    // `_rank_expr`). The web shows it twice; a LazyColumn cannot
                    // hold two items with one key, so the later copy is dropped.
                    val base = if (reset) emptyList() else s.cards
                    val seen = base.mapTo(HashSet()) { it.postId }
                    s.copy(
                        cards = base + page.cards.filter { seen.add(it.postId) },
                        next = page.nextCursor,
                        endReached = page.nextCursor == null,
                        loading = false,
                        refreshing = false,
                    )
                }
            } catch (e: Exception) {
                if (e is kotlinx.coroutines.CancellationException) throw e
                _state.update { it.copy(loading = false, refreshing = false, error = e.message ?: e.toString()) }
            }
        }
    }

    fun retry() {
        _state.update { it.copy(error = null) }
        load(reset = _state.value.cards.isEmpty())
    }

    init {
        // One path for every tap, here or on an article: whatever was recorded
        // replaces the card's controls.
        viewModelScope.launch {
            api.feedbackChanges.collect { change ->
                _state.update { s ->
                    s.copy(cards = s.cards.map { if (it.postId == change.postId) it.copy(feedback = change.feedback) else it })
                }
            }
        }
    }

    fun toggle(card: Card, kind: String) = mutate { api.toggleSignal(card.postId, card.feedback, kind) }

    fun toggleTopic(card: Card, slug: String, kind: String) =
        mutate { api.toggleTopic(card.postId, card.feedback, slug, kind) }

    private fun mutate(action: suspend () -> Unit) {
        viewModelScope.launch {
            try {
                action()
            } catch (e: Exception) {
                if (e is kotlinx.coroutines.CancellationException) throw e
                _state.update { it.copy(error = e.message ?: e.toString()) }
            }
        }
    }
}
