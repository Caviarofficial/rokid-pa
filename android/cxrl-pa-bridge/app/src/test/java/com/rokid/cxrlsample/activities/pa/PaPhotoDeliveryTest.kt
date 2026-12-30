package com.rokid.cxrlsample.activities.pa

import org.junit.Assert.*
import org.junit.Test

class PaPhotoDeliveryTest {
    @Test
    fun unknownLateFramesRemainInReviewAfterSessionRecovery() {
        val delivery = PaPhotoDelivery()
        delivery.lostTerminal()
        assertTrue(delivery.requiresReview)
        assertEquals(PaPhotoDelivery.Result.REVIEW, delivery.receive("first-capture"))
        assertEquals(PaPhotoDelivery.Result.REVIEW, delivery.receive("second-capture"))
        assertEquals(PaPhotoDelivery.Result.DUPLICATE, delivery.receive("first-capture"))
    }

    @Test
    fun exactReplayIsDiscardedAfterAnOrdinaryCapture() {
        val delivery = PaPhotoDelivery()
        assertFalse(delivery.requiresReview)
        assertEquals(PaPhotoDelivery.Result.ATTACH, delivery.receive("fresh"))
        assertEquals(PaPhotoDelivery.Result.DUPLICATE, delivery.receive("fresh"))
        assertEquals(PaPhotoDelivery.Result.ATTACH, delivery.receive("next-fresh"))
    }
}
