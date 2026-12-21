package app.ccbuffet.mobile

import androidx.compose.foundation.layout.*
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.LazyListScope
import androidx.compose.foundation.lazy.LazyListState
import androidx.compose.material3.*
import androidx.compose.material3.pulltorefresh.PullToRefreshBox
import androidx.compose.material3.pulltorefresh.rememberPullToRefreshState
import androidx.compose.runtime.*
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.compose.LocalLifecycleOwner
import androidx.lifecycle.compose.currentStateAsState
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.collectLatest
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.unit.dp

/** Same nested-scroll gesture and progress indicator as Hentai-Park's Android Discovery.kt. */
@OptIn(ExperimentalMaterial3Api::class)
@Composable internal fun SiteRefreshList(
    modifier: Modifier,
    state: LazyListState,
    refreshing: Boolean,
    onRefresh: () -> Unit,
    contentPadding: PaddingValues = PaddingValues(0.dp),
    verticalArrangement: Arrangement.Vertical = Arrangement.Top,
    autoPage: Int? = null,
    loadNext: () -> Unit = {},
    content: LazyListScope.() -> Unit,
) {
    val pull = rememberPullToRefreshState()
    val lifecycle by LocalLifecycleOwner.current.lifecycle.currentStateAsState()
    val request by rememberUpdatedState(loadNext)
    if (autoPage != null && lifecycle == Lifecycle.State.RESUMED && !refreshing) {
        LaunchedEffect(state, autoPage) {
            snapshotFlow {
                !pull.isAnimating && pull.distanceFraction == 0f &&
                    state.layoutInfo.visibleItemsInfo.any { it.key == "load-more" }
            }.collectLatest { ready ->
                // Briefly passing the footer or pulling down must not enqueue a second request.
                if (ready) {
                    delay(360)
                    request()
                }
            }
        }
    }
    PullToRefreshBox(isRefreshing = refreshing, onRefresh = onRefresh, state = pull, modifier = modifier) {
        // A successful reload supplies a new list state, also retrying any failed covers.
        // Keep the old composition and its position throughout a slow or failed request.
        key(state) {
            LazyColumn(Modifier.fillMaxSize(), state, contentPadding = contentPadding,
                verticalArrangement = verticalArrangement, content = content)
        }
    }
}

@Composable internal fun RefreshFailure(message: String, retry: () -> Unit) {
    Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
        Text("刷新失败，已保留原内容。$message", style = MaterialTheme.typography.bodySmall,
            color = colors.error, modifier = Modifier.weight(1f))
        TextButton(onClick = retry) { Text("重试") }
    }
}
