package org.openrailfanai.app

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class ChatStateMachineTest {
    @Test fun bufferedTextAndThinkingFlushTogetherAndReplaceKeepsLaterChunks() {
        val machine = ChatStateMachine()
        val id = machine.begin("G1", "mixed")
        val buffer = ChatDeltaBuffer(id)
        assertTrue(buffer.append("answer", "上"))
        assertFalse(buffer.append("delta", "海"))
        assertFalse(buffer.append("think", "检索"))
        assertFalse(buffer.append("thinking", "中"))
        assertTrue(buffer.flush(machine))
        assertEquals("上海", machine.state.answer)
        assertEquals("检索中", machine.state.thinking)
        assertEquals(ChatPhase.STREAMING, machine.state.phase)
        assertFalse(buffer.flush(machine))
        assertTrue(buffer.append("answer", "站"))
        assertFalse(buffer.append("replace", "上海虹桥"))
        assertFalse(buffer.append("answer", "站"))
        assertTrue(buffer.flush(machine))
        assertEquals("上海虹桥站", machine.state.answer)
        assertEquals("检索中", machine.state.thinking)
        assertTrue(buffer.append("replace", ""))
        assertTrue(buffer.flush(machine))
        assertEquals("", machine.state.answer)
    }

    @Test fun stopFlushesPendingFrameAndOldBufferCannotLeakAcrossRequests() {
        val machine = ChatStateMachine()
        val first = machine.begin("G1", "one")
        val pending = ChatDeltaBuffer(first)
        pending.append("answer", "还没到下一帧")
        pending.append("thinking", "思考片段")
        assertTrue(pending.flush(machine, close = true))
        assertTrue(machine.stop(first))
        assertEquals("还没到下一帧", machine.state.answer)
        assertEquals("思考片段", machine.state.thinking)
        val second = machine.begin("G2", "two")
        assertFalse(pending.append("answer", "迟到的回答"))
        assertFalse(pending.flush(machine))
        val late = ChatDeltaBuffer(first)
        late.append("replace", "过期的替换")
        late.append("think", "过期的思考")
        assertFalse(late.flush(machine, close = true))
        assertEquals("", machine.state.answer)
        assertEquals("", machine.state.thinking)
        val fresh = ChatDeltaBuffer(second)
        fresh.append("answer", "新回答")
        assertTrue(fresh.flush(machine))
        assertEquals("新回答", machine.state.answer)
        assertFalse(fresh.flush(machine, close = true))
        assertTrue(fresh.closed)
    }

    @Test fun stopPreservesPartialAnswerAndIgnoresLateEvents() {
        val machine = ChatStateMachine()
        val id = machine.begin("G8932", "request-1")
        machine.onEvent(id, "answer", delta = "已返回内容")
        assertTrue(machine.stop(id))
        assertEquals(ChatPhase.STOPPED, machine.state.phase)
        assertEquals("已返回内容", machine.state.answer)
        assertFalse(machine.onEvent(id, "answer", delta = "迟到内容"))
    }

    @Test fun oldRequestCannotOverwriteNewRequest() {
        val machine = ChatStateMachine()
        val first = machine.begin("first", "one")
        machine.onEvent(first, "answer", delta = "keep")
        machine.stop(first)
        val second = machine.begin("second", "two")
        assertFalse(machine.fail(first, "late error"))
        assertEquals(second, machine.state.requestId)
        assertEquals(ChatPhase.CONNECTING, machine.state.phase)
    }

    @Test fun readingModeChangesOnlyWhenExplicitlyRequested() {
        val machine = ChatStateMachine()
        machine.setReading(true)
        assertTrue(machine.state.reading)
        machine.setReading(false)
        assertFalse(machine.state.reading)
    }

    @Test fun streamErrorWaitsForDoneAndStillAllowsCancellation() {
        val machine = ChatStateMachine()
        val id = machine.begin("G8932", "error-then-done")
        assertTrue(machine.onEvent(id, "error", message = "模型不可用"))
        assertTrue(machine.state.busy)
        assertEquals("模型不可用", machine.state.error)
        assertTrue(machine.onEvent(id, "done"))
        assertTrue(machine.stop(id))
        assertFalse(machine.onEvent(id, "done"))
    }
}
