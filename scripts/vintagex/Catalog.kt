package com.example.vintagehaven.ui.screens

import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.material3.Button
import androidx.compose.material3.Text
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import org.json.JSONArray
import java.io.IOException
import java.net.HttpURLConnection
import java.net.URL

// Test-only catalog of available product IDs. Metadata stays in VintageX.
private fun loadCatalog(): Set<Int> {
    val connection = URL("http://127.0.0.1:17843/catalog").openConnection() as HttpURLConnection
    try {
        connection.connectTimeout = 4000
        connection.readTimeout = 4000
        connection.instanceFollowRedirects = false
        connection.useCaches = false
        val body = connection.inputStream.use { it.readBytes() }
        if (body.size != connection.contentLength) throw IOException("Incomplete catalog")
        val ids = JSONArray(body.decodeToString())
        return (0 until ids.length()).map { ids.getInt(it) }.toSet()
    } finally {
        connection.disconnect()
    }
}

@Composable
internal fun Catalog(content: @Composable (Set<Int>) -> Unit) {
    var attempt by remember { mutableStateOf(0) }
    var available by remember { mutableStateOf<Set<Int>?>(null) }
    var failed by remember { mutableStateOf(false) }
    LaunchedEffect(attempt) {
        try {
            val loaded = withContext(Dispatchers.IO) { loadCatalog() }
            available = loaded
        } catch (e: IOException) {
            failed = true
        } catch (e: org.json.JSONException) {
            failed = true
        }
    }
    val ids = available
    if (ids != null) {
        content(ids)
    } else {
        Box(Modifier.fillMaxSize(), contentAlignment = Alignment.Center) {
            if (failed) {
                Button(onClick = { failed = false; attempt++ }) { Text("Retry catalog") }
            } else {
                Text("Loading catalog")
            }
        }
    }
}
