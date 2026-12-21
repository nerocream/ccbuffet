package app.ccbuffet.mobile

import android.app.Application
import android.content.Intent
import android.net.Uri
import android.os.Bundle
import androidx.activity.ComponentActivity
import androidx.activity.compose.BackHandler
import androidx.activity.compose.setContent
import androidx.activity.viewModels
import androidx.compose.foundation.background
import androidx.compose.foundation.layout.*
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.unit.dp
import androidx.core.content.IntentCompat
import androidx.lifecycle.AndroidViewModel
import androidx.lifecycle.viewModelScope
import kotlinx.coroutines.*

/** This entry point deliberately has no reference to the network runtime or the translation engine. */
class ParkShareActivity : ComponentActivity() {
    private val model by viewModels<ParkShareModel>()
    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        model.accept(intent)
        setContent {
            ParkTheme(false) {
                Surface(Modifier.fillMaxSize()) {
                    val result = model.result
                    LaunchedEffect(result) {
                        if (result != null) {
                            startActivity(Intent(this@ParkShareActivity, MainActivity::class.java)
                                .setAction(PARK_INBOX)
                                .putExtra("saved", result)
                                .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK or Intent.FLAG_ACTIVITY_SINGLE_TOP or
                                    Intent.FLAG_ACTIVITY_CLEAR_TOP))
                            finish()
                        }
                    }
                    BackHandler { model.stop(); finish() }
                    Column(Modifier.fillMaxSize().background(colors.background).safeDrawingPadding().padding(28.dp),
                        horizontalAlignment = Alignment.CenterHorizontally, verticalArrangement = Arrangement.Center) {
                        Glyph("download", 30, accent)
                        Spacer(Modifier.height(18.dp))
                        Text(if (model.error.isEmpty()) "正在存入待汉化" else "未能保存", style = MaterialTheme.typography.titleLarge)
                        Spacer(Modifier.height(12.dp))
                        if (model.error.isEmpty()) LinearProgressIndicator(Modifier.width(180.dp))
                        else Text(model.error, color = muted)
                        Spacer(Modifier.height(12.dp))
                        TextButton(onClick = { model.stop(); finish() }) {
                            Text(if (model.error.isEmpty()) "取消" else "关闭")
                        }
                    }
                }
            }
        }
    }
    companion object { const val PARK_INBOX = "app.ccbuffet.park.OPEN_INBOX" }
}

class ParkShareModel(app: Application) : AndroidViewModel(app) {
    var result by mutableStateOf<Boolean?>(null)
        private set
    var error by mutableStateOf("")
        private set
    private var started = false
    private val control = JobControl("接收分享") {}
    fun stop() = control.toggle(true)
    override fun onCleared() { stop() }
    fun accept(intent: Intent) {
        if (started) return
        started = true
        viewModelScope.launch {
            try {
                val added = withContext(Dispatchers.IO) {
                    val context = getApplication<Application>()
                    val inbox = ParkInbox.of(context)
                    val mime = intent.type?.substringBefore(';')?.lowercase().orEmpty()
                    if (intent.action == Intent.ACTION_SEND && mime == "text/plain") {
                        val raw = intent.getCharSequenceExtra(Intent.EXTRA_TEXT)?.toString().orEmpty()
                        control.check()
                        inbox.add(ParkLinks.sharedText(raw))
                    } else {
                        val uris = when (intent.action) {
                            Intent.ACTION_SEND -> listOfNotNull(IntentCompat.getParcelableExtra(intent, Intent.EXTRA_STREAM, Uri::class.java))
                            Intent.ACTION_SEND_MULTIPLE -> IntentCompat.getParcelableArrayListExtra(intent, Intent.EXTRA_STREAM, Uri::class.java).orEmpty()
                            Intent.ACTION_VIEW -> listOfNotNull(intent.data)
                            else -> throw UserProblem("无法识别分享类型")
                        }
                        inbox.receive(context, uris, mime, control)
                    }
                }
                result = added
            } catch (e: CancellationException) { throw e }
            catch (e: Exception) { error = e.userMessage() }
        }
    }
}
