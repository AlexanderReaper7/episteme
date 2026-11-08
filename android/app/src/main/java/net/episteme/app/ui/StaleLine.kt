package net.episteme.app.ui

import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.unit.dp
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import net.episteme.app.data.Api
import net.episteme.app.ui.theme.Palette

/** While the screen shows answers the phone kept and the server has not answered
 * since, a line saying when the oldest of them was fetched (0068). */
@Composable
fun StaleLine(api: Api, modifier: Modifier = Modifier) {
    val since by api.staleSince.collectAsStateWithLifecycle()
    since?.let {
        Text(
            "No answer from Episteme: showing what it sent at ${formatAt(it)}",
            modifier.fillMaxWidth().padding(horizontal = 16.dp, vertical = 6.dp),
            style = MaterialTheme.typography.labelMedium,
            color = Palette.warn,
        )
    }
}
