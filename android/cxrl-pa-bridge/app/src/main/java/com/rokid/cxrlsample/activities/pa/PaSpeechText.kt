package com.rokid.cxrlsample.activities.pa

/** Split for the platform TTS limit without losing the tail or breaking emoji. */
object PaSpeechText {
    fun reply(detail: String?, lines: List<String>): String =
        detail?.takeIf {it.isNotBlank()} ?: lines.joinToString("\n")

    fun chunks(text: String, limit: Int): List<String> {
        require(limit >= 2)
        if(text.isBlank()) return emptyList()
        val result=mutableListOf<String>()
        var start=0
        while(start<text.length) {
            var end=minOf(start+limit,text.length)
            if(end<text.length && text[end-1].isHighSurrogate() && text[end].isLowSurrogate())end--
            if(end<text.length) {
                val boundary=(end-1 downTo start+(end-start)/2).firstOrNull {text[it] in "。！？!?；;\n"}
                if(boundary!=null)end=boundary+1
            }
            result.add(text.substring(start,end));start=end
        }
        return result
    }
}
