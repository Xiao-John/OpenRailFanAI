package org.openrailfanai.app

import org.junit.Assert.*
import org.junit.Test

class TrainComparisonTest {
    private val fast = ComparisonTrain("G1", 490, 600, "2026-12-29", listOf("中间站"), "图定")
    private val early = ComparisonTrain("G2", 420, 590, "2026-12-29", emptyList(), "图定")
    private val data = TrainComparison("北京南", "南京南", "2026-12-29", listOf(listOf("after"), listOf("before")),
        listOf(fast, early), emptyList(), "arrival", null, null, listOf("GTFS"))

    @Test fun rangesIncludeBothEndpointsAndHandleEmptyState() {
        assertEquals(listOf(fast), data.visible(490, 600, "arrival"))
        assertEquals(emptyList<ComparisonTrain>(), data.visible(490, 599, "arrival"))
        assertEquals(early, data.visible(420, 600, "arrival").first())
        assertEquals(fast, data.visible(420, 600, "duration").first())
        assertEquals(early, data.visible(420, 600, "stops").first())
    }

    @Test fun overnightTimesKeepDayAndQuestionKeepsLimits() {
        assertEquals("06:04 +1", comparisonTime(1804))
        assertEquals("00:01 +2", comparisonTime(2881))
        assertEquals("1时50分", comparisonDuration(fast.duration))
        val question = data.question(fast, 490, 600, "duration")
        for (field in listOf("08:10", "10:00", "用时", "G1", "南京南")) assertTrue(field in question)
        assertTrue("GTFS" in data.clipboard())
    }
}
