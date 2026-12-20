package com.example.orangesoda

import android.content.Context
import android.content.Intent
import android.os.Bundle
import android.provider.AlarmClock
import androidx.activity.ComponentActivity
import androidx.activity.compose.setContent
import androidx.activity.enableEdgeToEdge
import androidx.compose.foundation.background
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.lazy.rememberLazyListState
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.KeyboardActions
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.foundation.text.selection.SelectionContainer
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.input.ImeAction
import androidx.compose.ui.text.input.PasswordVisualTransformation
import androidx.compose.ui.unit.dp
import com.example.orangesoda.ui.theme.OrangeSodaTheme
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import org.json.JSONObject
import java.net.HttpURLConnection
import java.net.URL
import java.util.Calendar

const val SERVER_URL = "https://my-ai-4wlp.onrender.com/chat"
const val USER_NAME = "Dhruv"

data class ChatMsg(val fromUser: Boolean, val text: String)
data class Reply(val text: String, val actions: List<JSONObject>)

suspend fun askServer(token: String, text: String): Reply = withContext(Dispatchers.IO) {
    try {
        val conn = URL(SERVER_URL).openConnection() as HttpURLConnection
        conn.requestMethod = "POST"
        conn.connectTimeout = 30000
        conn.readTimeout = 120000
        conn.doOutput = true
        conn.setRequestProperty("Content-Type", "application/json")
        conn.setRequestProperty("Authorization", "Bearer $token")
        val body = JSONObject().put("text", text).put("client", "android").toString()
        conn.outputStream.use { it.write(body.toByteArray()) }
        val code = conn.responseCode
        val stream = if (code in 200..299) conn.inputStream else conn.errorStream
        val raw = stream?.bufferedReader()?.use { it.readText() } ?: ""
        when {
            code == 401 -> Reply("Wrong password. Tap Password to change it.", emptyList())
            code == 429 -> Reply("Too many wrong passwords. Try again in 10 minutes.", emptyList())
            code !in 200..299 -> Reply("Server problem ($code).", emptyList())
            else -> {
                val j = JSONObject(raw)
                val arr = j.optJSONArray("actions")
                val list = mutableListOf<JSONObject>()
                if (arr != null) {
                    for (i in 0 until arr.length()) list.add(arr.getJSONObject(i))
                }
                Reply(j.optString("reply", "(no reply)"), list)
            }
        }
    } catch (e: Exception) {
        Reply("Could not reach the server. Check your internet. (${e.javaClass.simpleName})", emptyList())
    }
}

fun runAction(context: Context, a: JSONObject): Boolean {
    return try {
        when (a.optString("type")) {
            "timer" -> {
                val i = Intent(AlarmClock.ACTION_SET_TIMER)
                    .putExtra(AlarmClock.EXTRA_LENGTH, a.optInt("seconds", 60))
                    .putExtra(AlarmClock.EXTRA_MESSAGE, a.optString("label", "timer"))
                    .putExtra(AlarmClock.EXTRA_SKIP_UI, true)
                context.startActivity(i)
                true
            }
            "alarm" -> {
                val i = Intent(AlarmClock.ACTION_SET_ALARM)
                    .putExtra(AlarmClock.EXTRA_HOUR, a.optInt("hour", 7))
                    .putExtra(AlarmClock.EXTRA_MINUTES, a.optInt("minute", 0))
                    .putExtra(AlarmClock.EXTRA_MESSAGE, a.optString("label", "alarm"))
                    .putExtra(AlarmClock.EXTRA_SKIP_UI, true)
                context.startActivity(i)
                true
            }
            else -> false
        }
    } catch (e: Exception) {
        false
    }
}

fun greeting(): String {
    val h = Calendar.getInstance().get(Calendar.HOUR_OF_DAY)
    return if (h < 12) "Good Morning" else if (h < 17) "Good Afternoon" else "Good Evening"
}

class MainActivity : ComponentActivity() {
    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        enableEdgeToEdge()
        setContent {
            OrangeSodaTheme {
                Surface(modifier = Modifier.fillMaxSize(), color = MaterialTheme.colorScheme.background) {
                    ChatScreen()
                }
            }
        }
    }
}

@Composable
fun ChatScreen() {
    val context = LocalContext.current
    val prefs = remember { context.getSharedPreferences("orangesoda", Context.MODE_PRIVATE) }
    var token by remember { mutableStateOf(prefs.getString("token", "") ?: "") }
    var showPass by remember { mutableStateOf(token.isEmpty()) }
    var input by remember { mutableStateOf("") }
    var busy by remember { mutableStateOf(false) }
    val messages = remember { mutableStateListOf<ChatMsg>() }
    val listState = rememberLazyListState()
    val scope = rememberCoroutineScope()

    val showConfirm = !busy && messages.lastOrNull()?.let { !it.fromUser && it.text.startsWith("Confirm:") } == true

    fun send(text: String) {
        val t = text.trim()
        if (t.isEmpty() || busy) return
        if (token.isEmpty()) { showPass = true; return }
        messages.add(ChatMsg(true, t))
        input = ""
        busy = true
        scope.launch {
            val r = askServer(token, t)
            messages.add(ChatMsg(false, r.text))
            for (a in r.actions) {
                if (!runAction(context, a)) {
                    messages.add(ChatMsg(false, "(I could not set that on this phone.)"))
                }
            }
            busy = false
        }
    }

    LaunchedEffect(messages.size, busy) {
        val total = messages.size + (if (busy) 1 else 0) + (if (showConfirm) 1 else 0)
        if (total > 0) listState.animateScrollToItem(total - 1)
    }

    Column(
        modifier = Modifier
            .fillMaxSize()
            .background(MaterialTheme.colorScheme.background)
            .systemBarsPadding()
            .imePadding()
    ) {
        Row(
            modifier = Modifier.fillMaxWidth().padding(horizontal = 16.dp, vertical = 8.dp),
            verticalAlignment = Alignment.CenterVertically
        ) {
            Text("OrangeSoda", style = MaterialTheme.typography.titleLarge, modifier = Modifier.weight(1f))
            TextButton(onClick = { messages.clear() }) { Text("New chat") }
            TextButton(onClick = { showPass = true }) { Text("Password") }
        }

        Box(modifier = Modifier.weight(1f).fillMaxWidth()) {
            if (messages.isEmpty()) {
                Text(
                    greeting() + ", " + USER_NAME,
                    style = MaterialTheme.typography.headlineMedium,
                    modifier = Modifier.align(Alignment.Center).padding(24.dp)
                )
            } else {
                SelectionContainer {
                    LazyColumn(
                        state = listState,
                        contentPadding = PaddingValues(16.dp),
                        verticalArrangement = Arrangement.spacedBy(16.dp),
                        modifier = Modifier.fillMaxSize()
                    ) {
                        items(messages) { m ->
                            if (m.fromUser) {
                                Row(modifier = Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.End) {
                                    Text(
                                        m.text,
                                        modifier = Modifier
                                            .background(MaterialTheme.colorScheme.surfaceVariant, RoundedCornerShape(16.dp))
                                            .padding(horizontal = 14.dp, vertical = 10.dp)
                                    )
                                }
                            } else {
                                Text(m.text, modifier = Modifier.fillMaxWidth())
                            }
                        }
                        if (busy) {
                            item {
                                Text(
                                    "Thinking... (the first message can take up to a minute)",
                                    color = MaterialTheme.colorScheme.onSurfaceVariant
                                )
                            }
                        }
                        if (showConfirm) {
                            item {
                                Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                                    Button(onClick = { send("yes") }) { Text("Yes") }
                                    OutlinedButton(onClick = { send("no") }) { Text("No") }
                                }
                            }
                        }
                    }
                }
            }
        }

        Row(
            modifier = Modifier.fillMaxWidth().padding(12.dp),
            verticalAlignment = Alignment.CenterVertically
        ) {
            OutlinedTextField(
                value = input,
                onValueChange = { input = it },
                placeholder = { Text("Message OrangeSoda...") },
                shape = RoundedCornerShape(24.dp),
                maxLines = 4,
                keyboardOptions = KeyboardOptions(imeAction = ImeAction.Send),
                keyboardActions = KeyboardActions(onSend = { send(input) }),
                modifier = Modifier.weight(1f)
            )
            Spacer(Modifier.width(8.dp))
            Button(
                onClick = { send(input) },
                enabled = !busy && input.isNotBlank(),
                shape = CircleShape,
                contentPadding = PaddingValues(0.dp),
                modifier = Modifier.size(52.dp)
            ) { Text("\u2191") }
        }
    }

    if (showPass) {
        var draft by remember { mutableStateOf("") }
        AlertDialog(
            onDismissRequest = { if (token.isNotEmpty()) showPass = false },
            title = { Text("Enter your password") },
            text = {
                OutlinedTextField(
                    value = draft,
                    onValueChange = { draft = it },
                    singleLine = true,
                    visualTransformation = PasswordVisualTransformation()
                )
            },
            confirmButton = {
                TextButton(onClick = {
                    val v = draft.trim()
                    if (v.isNotEmpty()) {
                        token = v
                        prefs.edit().putString("token", v).apply()
                        showPass = false
                    }
                }) { Text("Save") }
            }
        )
    }
}
