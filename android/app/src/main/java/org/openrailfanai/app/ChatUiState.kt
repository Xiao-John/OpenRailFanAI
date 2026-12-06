package org.openrailfanai.app

import java.util.UUID

enum class ChatPhase { IDLE, CONNECTING, STREAMING, COMPLETED, FAILED, STOPPED }

data class ChatUiState(
    val requestId: String? = null,
    val query: String = "",
    val phase: ChatPhase = ChatPhase.IDLE,
    val stage: String = "",
    val recognized: String = "",
    val answer: String = "",
    val results: List<DisplayResult> = emptyList(),
    val error: String? = null,
    val intent: String? = null,
    val sources: List<String> = emptyList(),
    val usageJson: String = "{}",
    val latencyMs: Double? = null,
    val processLogs: List<String> = emptyList(),
    val reading: Boolean = false,
    val thinking: String = "",
    val toolSteps: List<ToolStep> = emptyList(),
    val answerPolicy: String? = null,
    val memoryContext: MemoryContextInfo? = null,
    val assistantProfileJson: String? = null,
    val assistantPersonalityJson: String? = null,
) {
    val busy: Boolean get() = phase == ChatPhase.CONNECTING || phase == ChatPhase.STREAMING
    val terminal: Boolean get() = phase == ChatPhase.COMPLETED || phase == ChatPhase.FAILED || phase == ChatPhase.STOPPED
}

/** Request-id guarded reducer: late callbacks can never replace a newer conversation state. */
class ChatStateMachine(initial: ChatUiState = ChatUiState()) {
    var state: ChatUiState = initial
        private set
    private var preserveResultsOnComplete = false
    private val streamedCardIds = mutableListOf<String?>()

    fun reset() {
        state = ChatUiState()
        preserveResultsOnComplete = false
        streamedCardIds.clear()
    }

    fun begin(query: String, id: String = UUID.randomUUID().toString(), preserveResults: Boolean = false): String {
        check(!state.busy) { "An active request must be stopped before another request starts" }
        preserveResultsOnComplete = preserveResults
        streamedCardIds.clear()
        state = ChatUiState(requestId = id, query = query, phase = ChatPhase.CONNECTING,
            results = if (preserveResults) state.results else emptyList())
        return id
    }

    fun onEvent(
        id: String,
        type: String,
        delta: String = "",
        text: String = "",
        message: String = "",
        stage: String = "",
        recognized: String = "",
        thinking: String = "",
        toolStep: ToolStep? = null,
        displayCard: DisplayResult? = null,
        displayCardId: String? = null,
        memoryContext: MemoryContextInfo? = null,
        assistantProfileJson: String? = null,
        assistantPersonalityJson: String? = null,
    ): Boolean {
        if (!accepts(id)) return false
        state = when (type) {
            "stage" -> state.copy(phase = ChatPhase.STREAMING, stage = stage, recognized = recognized.ifBlank { state.recognized })
            "tool_call" -> {
                val updated = if (toolStep != null) upsertToolStep(state.toolSteps, toolStep) else state.toolSteps
                state.copy(phase = ChatPhase.STREAMING, stage = toolStep?.label?.ifBlank { "agent_tool" } ?: state.stage, toolSteps = updated)
            }
            "tool_result" -> {
                val updated = if (toolStep != null) upsertToolStep(state.toolSteps, toolStep) else state.toolSteps
                state.copy(phase = ChatPhase.STREAMING, toolSteps = updated)
            }
            "display_result" -> {
                val updated = if (displayCard != null) upsertDisplayCard(state.results, displayCardId, displayCard) else state.results
                state.copy(phase = ChatPhase.STREAMING, results = updated)
            }
            "memory_context" -> {
                val ctx = if (memoryContext?.stale == true) memoryContext.copy(refs = emptyList()) else memoryContext
                state.copy(phase = ChatPhase.STREAMING, memoryContext = ctx)
            }
            "assistant_profile" -> state.copy(phase = ChatPhase.STREAMING, assistantProfileJson = assistantProfileJson ?: state.assistantProfileJson)
            "assistant_personality" -> state.copy(phase = ChatPhase.STREAMING, assistantPersonalityJson = assistantPersonalityJson ?: state.assistantPersonalityJson)
            "answer" -> state.copy(phase = ChatPhase.STREAMING, answer = state.answer + delta)
            "replace" -> state.copy(phase = ChatPhase.STREAMING, answer = text)
            "think", "thinking" -> state.copy(phase = ChatPhase.STREAMING, thinking = state.thinking + delta)
            "done" -> state.copy(thinking = thinking.ifBlank { state.thinking })
            // An SSE error is followed by done (which can still contain useful
            // structured results). The HTTP outcome owns terminal completion.
            "error" -> state.copy(phase = ChatPhase.STREAMING, error = message.ifBlank { "查询失败" })
            else -> state
        }
        return true
    }

    private fun upsertToolStep(steps: List<ToolStep>, incoming: ToolStep): List<ToolStep> {
        val index = steps.indexOfFirst { it.callId == incoming.callId }
        return if (index >= 0) steps.toMutableList().also { it[index] = incoming } else steps + incoming
    }

    private fun upsertDisplayCard(cards: List<DisplayResult>, cardId: String?, incoming: DisplayResult): List<DisplayResult> {
        val normalizedId = cardId?.takeIf(String::isNotBlank)
        if (normalizedId != null) {
            val index = streamedCardIds.indexOfFirst { it == normalizedId }
            if (index >= 0 && index < cards.size) {
                return cards.toMutableList().also { it[index] = incoming }
            }
        }
        streamedCardIds.add(normalizedId)
        return cards + incoming
    }

    fun complete(id: String, outcome: ChatStreamOutcome): Boolean {
        if (!accepts(id)) return false
        val finalSteps = if (outcome.toolSteps.isNotEmpty()) outcome.toolSteps else state.toolSteps
        state = state.copy(
            phase = if (outcome.error == null) ChatPhase.COMPLETED else ChatPhase.FAILED,
            answer = outcome.answer,
            thinking = outcome.thinking,
            results = if (preserveResultsOnComplete) mergeResults(state.results, outcome.displayResults) else outcome.displayResults,
            error = outcome.error,
            intent = outcome.intent,
            sources = outcome.sources,
            usageJson = outcome.usage.toString(),
            latencyMs = outcome.latencyMs,
            processLogs = outcome.processLogs,
            toolSteps = finalSteps,
            answerPolicy = outcome.answerPolicy,
            memoryContext = outcome.memoryContext ?: state.memoryContext,
            assistantProfileJson = outcome.assistantProfile?.toString() ?: state.assistantProfileJson,
            assistantPersonalityJson = outcome.assistantPersonality?.toString() ?: state.assistantPersonalityJson,
        )
        preserveResultsOnComplete = false
        return true
    }

    fun fail(id: String, message: String): Boolean {
        if (!accepts(id)) return false
        state = state.copy(phase = ChatPhase.FAILED, error = message)
        return true
    }

    fun stop(id: String): Boolean {
        if (state.requestId != id || !state.busy) return false
        state = state.copy(phase = ChatPhase.STOPPED)
        return true
    }

    fun setReading(reading: Boolean) { state = state.copy(reading = reading) }

    private fun accepts(id: String): Boolean = state.requestId == id && state.busy

    private fun mergeResults(previous: List<DisplayResult>, incoming: List<DisplayResult>): List<DisplayResult> {
        fun flatten(items: List<DisplayResult>) = items.flatMap {
            if (it is TrainBatchDisplay) it.value.items else listOf(it)
        }
        val oldItems = flatten(previous)
        val newItems = flatten(incoming)
        val merged = LinkedHashMap<String, DisplayResult>()
        (oldItems + newItems).forEachIndexed { index, result ->
            val code = when (result) {
                is TrainScheduleDisplay -> result.value.trainCode
                else -> null
            }
            val date = (result as? TrainScheduleDisplay)?.value?.date.orEmpty()
            merged[code?.let { "${it.uppercase()}@$date" } ?: "#${index}"] = result
        }
        val items = merged.values.toList()
        val wasBatch = previous.any { it is TrainBatchDisplay } || incoming.any { it is TrainBatchDisplay }
        if (!wasBatch) return items
        val schedules = items.filterIsInstance<TrainScheduleDisplay>()
        val batches = schedules.groupBy { it.value.date }.values.map { group ->
            val status = if (group.any { it.value.status != "success" }) "partial" else "success"
            TrainBatchDisplay(BatchScheduleResult(status, group))
        }
        return batches + items.filterNot { it is TrainScheduleDisplay }
    }
}
