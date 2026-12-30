package com.rokid.cxrlsample.activities.pa

import org.junit.Assert.*
import org.junit.Test

class PaSpeechTextTest {
    @Test fun fullReplyTakesPriorityOverGlassesSummary() {
        val full="第一行超过二十个字，也不能在这里截断。\n第二行。\n第三行。\n第四行是末尾。"
        assertEquals(full,PaSpeechText.reply(full,listOf("镜片摘要")))
        assertEquals("一\n二",PaSpeechText.reply(null,listOf("一","二")))
    }
    @Test fun preservesMultilineReplyBeyondPlatformLimit() {
        val text="第一段，不应只朗读这一行。\n"+"第二段包含完整内容。".repeat(500)+"\n最后一句必须读到这里。"
        val chunks=PaSpeechText.chunks(text,1000)
        assertEquals(text,chunks.joinToString(""))
        assertTrue(chunks.all {it.length<=1000})
        assertTrue(chunks.size>4)
        assertTrue(chunks.last().endsWith("最后一句必须读到这里。"))
    }
    @Test fun keepsSentenceBreaksAndMixedText() {
        val text="明天15:00，带上PA。\n不要取消原日程！最后一行。"
        val chunks=PaSpeechText.chunks(text,16)
        assertEquals(text,chunks.joinToString(""))
        assertTrue(chunks.first().endsWith("\n"))
    }
    @Test fun neverSplitsSurrogatePairs() {
        val text="你好🙂带伞🌧️明天见🙂".repeat(30)
        for(limit in 2..13) {
            val chunks=PaSpeechText.chunks(text,limit)
            assertEquals(text,chunks.joinToString(""))
            assertTrue(chunks.all {it.length<=limit && !it.first().isLowSurrogate() && !it.last().isHighSurrogate()})
        }
    }
    @Test fun emptyReplyHasNoSpeech() {assertTrue(PaSpeechText.chunks(" \n",1000).isEmpty())}
}
