package net.episteme.app.ui

import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.remember
import androidx.compose.ui.platform.LocalContext
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.compose.LocalLifecycleOwner
import androidx.lifecycle.repeatOnLifecycle
import androidx.lifecycle.viewmodel.navigation3.rememberViewModelStoreNavEntryDecorator
import androidx.navigation3.runtime.NavKey
import androidx.navigation3.runtime.entryProvider
import androidx.navigation3.runtime.rememberNavBackStack
import androidx.navigation3.runtime.rememberSaveableStateHolderNavEntryDecorator
import androidx.navigation3.ui.NavDisplay
import kotlinx.coroutines.flow.Flow
import net.episteme.app.EpistemeApplication
import net.episteme.app.playback.Narration
import net.episteme.app.ui.article.ArticleScreen
import net.episteme.app.ui.feed.FeedScreen
import net.episteme.app.ui.web.WebScreen

@Composable
fun App(opened: Flow<Opened>) {
    val context = LocalContext.current
    val api = (context.applicationContext as EpistemeApplication).api
    val backStack = rememberNavBackStack(FeedKey)
    val narration = remember { Narration(context, api) }
    DisposableEffect(narration) { onDispose { narration.release() } }

    val open: (String, String) -> Unit = { destination, title ->
        when (val r = route(api, destination, title)) {
            is Route.Native -> backStack.add(r.key)
            is Route.External -> openExternal(context, r.url)
        }
    }
    LaunchedEffect(opened) { opened.collect { open(it.destination, it.title) } }
    // While the app is on screen and shows answers the phone kept, it asks whether
    // the server answers again (0068)
    val lifecycle = LocalLifecycleOwner.current.lifecycle
    LaunchedEffect(api, lifecycle) { lifecycle.repeatOnLifecycle(Lifecycle.State.STARTED) { api.watchServer() } }
    val openKey: (NavKey) -> Unit = { backStack.add(it) }
    val back: () -> Unit = { backStack.removeLastOrNull() }

    NavDisplay(
        backStack = backStack,
        onBack = { backStack.removeLastOrNull() },
        entryDecorators = listOf(
            rememberSaveableStateHolderNavEntryDecorator(),
            rememberViewModelStoreNavEntryDecorator(),
        ),
        entryProvider = entryProvider {
            entry<FeedKey> { FeedScreen(api = api, open = open, openKey = openKey) }
            entry<ArticleKey> { key -> ArticleScreen(api = api, narration = narration, postId = key.postId, open = open, back = back) }
            entry<WebKey> { key -> WebScreen(api = api, key = key, open = open, back = back) }
        },
    )
}
