package genesis.bridge;

import java.nio.ByteBuffer;
import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import java.security.NoSuchAlgorithmException;
import java.util.ArrayList;
import java.util.List;
import java.util.regex.Pattern;

/**
 * GENESIS Bridge wire protocol v2 (bridge side). No Bitwig types: everything here is
 * exercised offline. Python twin: service/genesis_service/bridge_protocol.py. Spec: docs/bridge.md.
 *
 * <p>Payload (after Bitwig's 4-byte length framing): {@code op u8 | seq u16 BE | body}.
 * Replies are one JSON object per line ({@code \n}); RemoteConnection.send adds no length
 * prefix (host 2026-12-10).
 */
final class BridgeProtocol {
    static final String HELLO_MAGIC = "GENESIS-BRIDGE-2";
    static final int PROTOCOL_VERSION = 2;
    static final int MAX_MESSAGE_BYTES = 1024;
    static final int MAX_HELLO_BYTES = 3 + HELLO_MAGIC.length() + 1 + 128;
    static final int MAX_PAIRS = 256;
    static final int MAX_PARAMS = 16;
    static final int SLOTS = 4;
    static final int FLAG_AT_NEXT_BAR = 1;
    static final String DIRECT_PREFIX = "CONTENTS/";
    private static final Pattern PARAM_ID = Pattern.compile("[a-z][a-z0-9_]*(\\.[a-z0-9_]+){1,3}");
    private static final Pattern TOKEN = Pattern.compile("[A-Za-z0-9_\\-]{16,128}");

    private BridgeProtocol() {
    }

    /** Thrown for any malformed or disallowed message; {@code code} goes into the error reply. */
    static final class Rejected extends Exception {
        private static final long serialVersionUID = 1L;
        final String code;

        Rejected(String code) {
            super(code);
            this.code = code;
        }
    }

    /** Parsed header. */
    record Message(char op, int seq, byte[] data) {
        int bodyOffset() {
            return 3;
        }

        int bodyLength() {
            return data.length - 3;
        }
    }

    record ParamWrite(String id, double value) {
        String directId() {
            return DIRECT_PREFIX + id;
        }
    }

    record ParamMessage(int slot, boolean atNextBar, List<ParamWrite> writes) {
    }

    static Message parse(byte[] data) throws Rejected {
        if (data == null || data.length < 3) {
            throw new Rejected("bad_message");
        }
        if (data.length > MAX_MESSAGE_BYTES) {
            throw new Rejected("too_large");
        }
        int seq = ((data[1] & 0xFF) << 8) | (data[2] & 0xFF);
        return new Message((char) (data[0] & 0xFF), seq, data);
    }

    /** Returns the presented token of a well-formed hello, else throws. */
    static String helloToken(Message m) throws Rejected {
        if (m.op() != 'H' || m.data().length > MAX_HELLO_BYTES) {
            throw new Rejected("hello_required");
        }
        String text = new String(m.data(), 3, m.bodyLength(), StandardCharsets.US_ASCII);
        String prefix = HELLO_MAGIC + " ";
        if (!text.startsWith(prefix)) {
            throw new Rejected("bad_hello");
        }
        String token = text.substring(prefix.length());
        if (!TOKEN.matcher(token).matches()) {
            throw new Rejected("bad_hello");
        }
        return token;
    }

    /** Constant-time comparison (both sides hashed first, so length does not leak either). */
    static boolean tokenMatches(String presented, String expected) {
        if (presented == null || expected == null || expected.isEmpty()) {
            return false;
        }
        try {
            MessageDigest a = MessageDigest.getInstance("SHA-256");
            MessageDigest b = MessageDigest.getInstance("SHA-256");
            byte[] x = a.digest(presented.getBytes(StandardCharsets.UTF_8));
            byte[] y = b.digest(expected.getBytes(StandardCharsets.UTF_8));
            return MessageDigest.isEqual(x, y);
        } catch (NoSuchAlgorithmException e) {
            return false;
        }
    }

    static int slot(Message m) throws Rejected {
        if (m.bodyLength() < 1) {
            throw new Rejected("bad_message");
        }
        int s = m.data()[3] & 0xFF;
        if (s < 1 || s > SLOTS) {
            throw new Rejected("bad_slot");
        }
        return s;
    }

    /** Bank protocol BEGIN velocity (host/nitro/genesis-bank-spike/bank_protocol.py). */
    static final int OP_BEGIN = 127;
    /** Mailbox sequence numbers run 1..255 (0 is the device's default and never sent). */
    static final int MAILBOX_SEQ_MAX = 255;

    static int nextMailboxSeq(int seq) {
        return seq % MAILBOX_SEQ_MAX + 1;
    }

    /** Checksum of one mailbox batch; identical to genesis.nitro mailbox() and test_dsp.mailbox_check. */
    static int[] mailboxCheck(int seq, int[] data) {
        int a = 1 + seq;
        int b = seq % 16369;
        for (int d : data) {
            a = (a + d + 1) % 16381;
            b = (b + a) % 16369;
        }
        return new int[] {a, b};
    }

    /** Normalized value of integer {@code v} for an integer parameter of range 0..max. */
    static double intNormalized(int v, int max) {
        return (double) v / max;
    }

    /** 'N': validates every pair before anything is injected (all-or-nothing per message). */
    static int[] notePairs(Message m) throws Rejected {
        int n = m.bodyLength() - 1;
        if (n < 2 || n % 2 != 0 || n / 2 > MAX_PAIRS) {
            throw new Rejected("bad_notes");
        }
        int[] out = new int[n];
        for (int i = 0; i < n; i += 2) {
            int key = m.data()[4 + i] & 0xFF;
            int vel = m.data()[5 + i] & 0xFF;
            if (key > 127 || vel < 1 || vel > 127) {
                throw new Rejected("bad_notes");
            }
            out[i] = key;
            out[i + 1] = vel;
        }
        return out;
    }

    static ParamMessage params(Message m) throws Rejected {
        int s = slot(m);
        ByteBuffer b = ByteBuffer.wrap(m.data(), 4, m.bodyLength() - 1);
        if (b.remaining() < 2) {
            throw new Rejected("bad_params");
        }
        int flags = b.get() & 0xFF;
        int count = b.get() & 0xFF;
        if (count < 1 || count > MAX_PARAMS || (flags & ~FLAG_AT_NEXT_BAR) != 0) {
            throw new Rejected("bad_params");
        }
        List<ParamWrite> writes = new ArrayList<>(count);
        for (int i = 0; i < count; i++) {
            if (b.remaining() < 9) {
                throw new Rejected("bad_params");
            }
            double v = b.getDouble();
            int len = b.get() & 0xFF;
            if (len < 1 || len > 64 || b.remaining() < len) {
                throw new Rejected("bad_params");
            }
            byte[] raw = new byte[len];
            b.get(raw);
            String id = new String(raw, StandardCharsets.US_ASCII);
            if (!PARAM_ID.matcher(id).matches()) {
                throw new Rejected("bad_param_id");
            }
            if (!(v >= 0.0 && v <= 1.0)) { // also rejects NaN
                throw new Rejected("bad_param_value");
            }
            writes.add(new ParamWrite(id, v));
        }
        if (b.remaining() != 0) {
            throw new Rejected("bad_params");
        }
        return new ParamMessage(s, (flags & FLAG_AT_NEXT_BAR) != 0, writes);
    }

    /** Extracts {@code "token": "..."} from the service token file JSON (url-safe value). */
    static String tokenFromJson(String json) {
        if (json == null) {
            return null;
        }
        java.util.regex.Matcher m = Pattern.compile("\"token\"\\s*:\\s*\"([A-Za-z0-9_\\-]{16,128})\"").matcher(json);
        return m.find() ? m.group(1) : null;
    }

    /** Per-connection token bucket: {@code capacity} messages, refilled at {@code perSecond}. */
    static final class RateLimiter {
        private final double capacity;
        private final double perMs;
        private double tokens;
        private long last;

        RateLimiter(double capacity, double perSecond, long nowMs) {
            this.capacity = capacity;
            this.perMs = perSecond / 1000.0;
            this.tokens = capacity;
            this.last = nowMs;
        }

        boolean allow(long nowMs) {
            tokens = Math.min(capacity, tokens + Math.max(0, nowMs - last) * perMs);
            last = nowMs;
            if (tokens >= 1.0) {
                tokens -= 1.0;
                return true;
            }
            return false;
        }
    }

    /** Hello failures across all connections: short cooldown after each, long lockout after many. */
    static final class AuthGuard {
        static final long COOLDOWN_MS = 2000;
        static final long LOCKOUT_MS = 60000;
        static final int MAX_FAILURES = 5;
        private long blockedUntil;
        private int failures;

        boolean blocked(long nowMs) {
            return nowMs < blockedUntil;
        }

        void failed(long nowMs) {
            failures++;
            blockedUntil = nowMs + (failures >= MAX_FAILURES ? LOCKOUT_MS : COOLDOWN_MS);
            if (failures >= MAX_FAILURES) {
                failures = 0;
            }
        }

        void succeeded() {
            failures = 0;
        }
    }

    /** Minimal JSON object writer for replies. */
    static final class Json {
        private final StringBuilder b = new StringBuilder("{");
        private boolean first = true;

        private Json key(String k) {
            if (!first) {
                b.append(',');
            }
            first = false;
            quote(b, k);
            b.append(':');
            return this;
        }

        Json put(String k, String v) {
            key(k);
            if (v == null) {
                b.append("null");
            } else {
                quote(b, v);
            }
            return this;
        }

        Json put(String k, long v) {
            key(k).b.append(v);
            return this;
        }

        Json put(String k, boolean v) {
            key(k).b.append(v);
            return this;
        }

        Json put(String k, double v) {
            key(k);
            if (Double.isFinite(v)) {
                b.append(v);
            } else {
                b.append("null");
            }
            return this;
        }

        Json raw(String k, String json) {
            key(k).b.append(json);
            return this;
        }

        String line() {
            return b + "}\n";
        }

        String object() {
            return b + "}";
        }

        static void quote(StringBuilder out, String s) {
            out.append('"');
            for (int i = 0; i < s.length(); i++) {
                char c = s.charAt(i);
                switch (c) {
                    case '"' -> out.append("\\\"");
                    case '\\' -> out.append("\\\\");
                    case '\n' -> out.append("\\n");
                    case '\r' -> out.append("\\r");
                    case '\t' -> out.append("\\t");
                    default -> {
                        if (c < 0x20) {
                            out.append(String.format("\\u%04x", (int) c));
                        } else {
                            out.append(c);
                        }
                    }
                }
            }
            out.append('"');
        }
    }

    static String reply(Message m, boolean ok) {
        return new Json().put("seq", m == null ? -1 : m.seq()).put("op", m == null ? "?" : String.valueOf(m.op()))
                .put("ok", ok).line();
    }

    static String error(Message m, String code) {
        return new Json().put("seq", m == null ? -1 : m.seq()).put("op", m == null ? "?" : String.valueOf(m.op()))
                .put("ok", false).put("error", code).line();
    }
}
