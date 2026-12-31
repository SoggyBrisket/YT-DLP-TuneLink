/*
 * Copyright (C) 2021 Muntashir Al-Islam
 * Modified 2025 Flyfish233
 *
 * GNU General Public License, version 3. From https://github.com/Flyfish233/spake2-java, tag 1.1.1.
 */

package com.flyfish233.crypto.spake2;

/**
 * Role identifiers for the two SPAKE2 participants.
 */
public enum Spake2Role {
    /** Initiator role traditionally named "Alice". */
    Alice,
    /** Responder role traditionally named "Bob". */
    Bob,
}
