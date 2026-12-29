package tunelink.link

import java.security.GeneralSecurityException
import org.junit.jupiter.api.Assertions.assertArrayEquals
import org.junit.jupiter.api.Assertions.assertEquals
import org.junit.jupiter.api.Assertions.assertThrows
import org.junit.jupiter.params.ParameterizedTest
import org.junit.jupiter.params.provider.MethodSource
import tunelink.core.Json
import tunelink.core.asObject
import tunelink.repo

class NoiseTest {
    @ParameterizedTest
    @MethodSource("vectors")
    fun `handshake and messages match the published vectors`(v: Map<String, Any?>) {
        fun bytes(name: String) = (v[name] as String).unhex()
        fun psk(name: String) = (v[name] as? List<*>)?.let { (it.single() as String).unhex() }
        val initiator = NoiseHandshake(
            true, bytes("init_prologue"), bytes("init_static"), bytes("init_remote_static"),
            psk("init_psks"), bytes("init_ephemeral"),
        )
        val responder = NoiseHandshake(
            false, bytes("resp_prologue"), bytes("resp_static"), null, psk("resp_psks"), bytes("resp_ephemeral"),
        )
        val messages = (v["messages"] as List<*>).map { m ->
            m.asObject()!!.let { (it["payload"] as String).unhex() to (it["ciphertext"] as String).unhex() }
        }
        assertArrayEquals(messages[0].second, initiator.writeFirst(messages[0].first))
        assertArrayEquals(messages[0].first, responder.readFirst(messages[0].second))
        assertArrayEquals(publicKeyOf(bytes("init_static")), responder.remoteStatic)
        assertArrayEquals(messages[1].second, responder.writeSecond(messages[1].first))
        assertArrayEquals(messages[1].first, initiator.readSecond(messages[1].second))
        assertArrayEquals(bytes("handshake_hash"), initiator.hash)
        assertArrayEquals(bytes("handshake_hash"), responder.hash)

        val (fromInitiator, toInitiator) = initiator.split()
        val (fromResponder, toResponder) = responder.split()
        for ((i, message) in messages.drop(2).withIndex()) {
            val (payload, sealed) = message
            assertArrayEquals(sealed, (if (i % 2 == 0) fromInitiator else fromResponder).encrypt(payload))
            assertArrayEquals(payload, (if (i % 2 == 0) toResponder else toInitiator).decrypt(sealed))
        }
        val altered = fromInitiator.encrypt(ByteArray(3)).also { it[0] = (it[0] + 1).toByte() }
        assertThrows(GeneralSecurityException::class.java) { toResponder.decrypt(altered) }
        assertThrows(GeneralSecurityException::class.java) { toResponder.decrypt(ByteArray(15)) }
    }

    private companion object {
        @JvmStatic
        fun vectors(): List<Map<String, Any?>> {
            val file = Json.parse(repo.resolve("protocol/noise-vectors.json").readText()).asObject()!!
            return (file["vectors"] as List<*>).map { it.asObject()!! }.also { assertEquals(2, it.size) }
        }

        fun String.unhex() = chunked(2).map { it.toInt(16).toByte() }.toByteArray()
    }
}
