package org.openrailfanai.app

import java.net.InetAddress
import java.net.ServerSocket
import java.util.concurrent.CopyOnWriteArrayList
import kotlin.concurrent.thread

/** JSON responses for the native zero-model workbench, including POST bodies. */
internal class WorkbenchFixture(val respond: (String, String) -> String) : AutoCloseable {
    private val socket = ServerSocket(0, 10, InetAddress.getByName("127.0.0.1"))
    val url = "http://127.0.0.1:${socket.localPort}"
    val requests = CopyOnWriteArrayList<String>()
    val bodies = CopyOnWriteArrayList<String>()
    private val worker = thread(isDaemon = true) {
        while (!socket.isClosed) runCatching {
            socket.accept().use { connection ->
                connection.soTimeout = 5_000
                val input = connection.getInputStream().buffered()
                fun line() = buildString {
                    while (true) {
                        val byte = input.read()
                        if (byte == -1 || byte == 10) break
                        if (byte != 13) append(byte.toChar())
                    }
                }
                val request = line()
                val headers = generateSequence { line().takeIf(String::isNotEmpty) }.toList()
                val length = headers.firstOrNull { it.startsWith("Content-Length:", ignoreCase = true) }
                    ?.substringAfter(':')?.trim()?.toIntOrNull() ?: 0
                val bytes = ByteArray(length)
                java.io.DataInputStream(input).readFully(bytes)
                val payload = String(bytes, Charsets.UTF_8)
                requests += request
                bodies += payload
                val body = respond(request, payload).toByteArray()
                connection.getOutputStream().use { output ->
                    output.write("HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: ${body.size}\r\nConnection: close\r\n\r\n".toByteArray())
                    output.write(body)
                }
            }
        }
    }
    override fun close() { socket.close(); worker.join(1_000) }
}
