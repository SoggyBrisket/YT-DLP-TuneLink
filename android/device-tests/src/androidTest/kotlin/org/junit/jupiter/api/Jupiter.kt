package org.junit.jupiter.api

import org.junit.Assert

// The few JUnit 5 names that core's tests use, on top of Android's JUnit 4.
typealias Test = org.junit.Test
typealias BeforeEach = org.junit.Before
typealias AfterEach = org.junit.After

object Assertions {
    fun assertEquals(expected: Any?, actual: Any?, message: String? = null) = Assert.assertEquals(message, expected, actual)
    fun assertEquals(expected: Long, actual: Long) = Assert.assertEquals(expected, actual)
    fun assertEquals(expected: Int, actual: Int) = Assert.assertEquals(expected, actual)
    fun assertArrayEquals(expected: ByteArray?, actual: ByteArray?) = Assert.assertArrayEquals(expected, actual)
    fun assertTrue(condition: Boolean, message: String? = null) = Assert.assertTrue(message, condition)
    fun assertFalse(condition: Boolean, message: String? = null) = Assert.assertFalse(message, condition)
    fun assertNull(actual: Any?, message: String? = null) = Assert.assertNull(message, actual)
    fun assertNotNull(actual: Any?, message: String? = null) = Assert.assertNotNull(message, actual)
    fun assertSame(expected: Any?, actual: Any?) = Assert.assertSame(expected, actual)
    fun <T : Throwable> assertThrows(type: Class<T>, code: () -> Unit): T = Assert.assertThrows(type) { code() }
    fun <T : Throwable> assertThrows(type: Class<T>, code: () -> Unit, message: String): T =
        Assert.assertThrows(message, type) { code() }
}
