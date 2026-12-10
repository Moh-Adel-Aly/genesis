package genesis.bridge;

import java.nio.ByteBuffer;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.ArrayDeque;
import java.util.ArrayList;
import java.util.HashMap;
import java.util.HashSet;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.UUID;

import com.bitwig.extension.callback.BooleanValueChangedCallback;
import com.bitwig.extension.callback.DoubleValueChangedCallback;
import com.bitwig.extension.controller.ControllerExtension;
import com.bitwig.extension.controller.api.ControllerHost;
import com.bitwig.extension.controller.api.Device;
import com.bitwig.extension.controller.api.DeviceBank;
import com.bitwig.extension.controller.api.Preferences;
import com.bitwig.extension.controller.api.RemoteConnection;
import com.bitwig.extension.controller.api.RemoteSocket;
import com.bitwig.extension.controller.api.SettableBooleanValue;
import com.bitwig.extension.controller.api.SettableStringValue;
import com.bitwig.extension.controller.api.Track;
import com.bitwig.extension.controller.api.TrackBank;
import com.bitwig.extension.controller.api.Transport;

import genesis.bridge.BridgeProtocol.Message;
import genesis.bridge.BridgeProtocol.ParamMessage;
import genesis.bridge.BridgeProtocol.ParamWrite;
import genesis.bridge.BridgeProtocol.Rejected;

/**
 * GENESIS Bridge: production delivery path from the GENESIS companion service to GENESIS
 * device instances (docs/bridge.md). Official Controller API only (no Patchbay).
 *
 * <ul>
 *   <li>TCP via {@code RemoteSocket} (port 58017). Bitwig binds it on all interfaces and the
 *       6.1.7 API exposes neither a bind address nor the peer address, so every session must
 *       authenticate with the service's token ({@code %LOCALAPPDATA%\GENESIS\service.token},
 *       compared in constant time) before anything else is accepted.</li>
 *   <li>Four instance slots, each with a per-project binding "Slot k track" (Studio I/O panel).
 *       Bank symbols and parameter writes for slot k go only to the single GENESIS device on the
 *       single track whose name equals the binding. Ambiguity (0 or 2+ tracks/devices) refuses
 *       delivery. No MIDI ports: bank symbols are written, MAILBOX_SIZE at a time and paced, into
 *       the device's hidden mailbox parameters (bank.mailbox.*); the device consumes a batch once
 *       its sequence number is new and its checksum matches.</li>
 *   <li>Parameter writes use {@code Device.setDirectParameterValueNormalized("CONTENTS/" + id)}
 *       (host-proven path, docs/host-matrix.md §6.6), immediately or at the next bar line.</li>
 *   <li>Test-only transport ops ('T') exist only while the "Enable test operations" preference
 *       is on (default off).</li>
 * </ul>
 */
final class GenesisBridgeExtension extends ControllerExtension {
    static final int DEFAULT_PORT = 58017;
    static final int TRACKS = 64;
    static final int MAX_CONNECTIONS = 4;
    static final long HELLO_TIMEOUT_MS = 3000;
    /** Production GENESIS device (host/nitro/genesis). Change in preferences to target another build. */
    static final String DEFAULT_DEVICE_UUID = "834dbe83-ac35-5307-bd60-8201783f1f5f";
    static final String[] REVERT_IDS = {"CONTENTS/action.revert", "CONTENTS/action.revert.press"};
    /** Generation buttons, in status order: AI Rhythm, New Melody, New Composition (level + click). */
    static final String[][] PRESS_IDS = {
        {"CONTENTS/action.ai_rhythm", "CONTENTS/action.ai_rhythm.press"},
        {"CONTENTS/action.new_melody", "CONTENTS/action.new_melody.press"},
        {"CONTENTS/action.new_composition", "CONTENTS/action.new_composition.press"},
    };
    /** Device values the service needs to build a request for a press (normalized 0..1). */
    static final String[] VALUE_IDS = {
        "rhythm.density", "rhythm.rotation", "rhythm.steps", "rhythm.division",
        "lane.bass.activity", "lane.pad.activity", "lane.counter.activity", "generation.variation",
        "setup.genre", "setup.key", "setup.scale", "setup.phrase_bars", "setup.pad_voices",
    };

    private final ControllerHost host;
    private Transport transport;
    private TrackBank tracks;
    private final Track[] track = new Track[TRACKS];
    private final DeviceBank[] deviceBank = new DeviceBank[TRACKS];
    private final Device[] device = new Device[TRACKS];
    private final List<Set<String>> paramIds = new ArrayList<>();
    private final double[][] revertLevel = new double[TRACKS][REVERT_IDS.length];
    private final int[] revertEdges = new int[TRACKS];
    private final double[][][] pressLevel = new double[TRACKS][PRESS_IDS.length][2];
    private final int[][] pressEdges = new int[TRACKS][PRESS_IDS.length];
    private final List<Map<String, Double>> values = new ArrayList<>();
    /** Mailbox (genesis.nitro mb_*): symbols per batch, pacing between batches. */
    static final int MAILBOX_SIZE = 64;
    static final int MAILBOX_PACE_MS = 30;
    static final String MB_SEQ = "CONTENTS/bank.mailbox.seq";
    static final String MB_CK_A = "CONTENTS/bank.mailbox.check_a";
    static final String MB_CK_B = "CONTENTS/bank.mailbox.check_b";
    private final List<ArrayDeque<Integer>> mailboxQueue = new ArrayList<>();
    private final int[] mailboxSeq = new int[TRACKS];
    private final int[] mailboxTrack = new int[BridgeProtocol.SLOTS + 1];
    private boolean pumpScheduled;
    private long batches;
    private final SettableStringValue[] slotTrack = new SettableStringValue[BridgeProtocol.SLOTS + 1];
    private final List<List<ParamWrite>> deferred = new ArrayList<>();
    private SettableBooleanValue testOps;
    private SettableBooleanValue debugLog;
    private final BridgeProtocol.AuthGuard authGuard = new BridgeProtocol.AuthGuard();
    private final List<Session> sessions = new ArrayList<>();
    private long lastBar = Long.MIN_VALUE;
    private long injected;
    private long rejected;

    /** One TCP connection. */
    private final class Session {
        final RemoteConnection connection;
        final BridgeProtocol.RateLimiter limiter = new BridgeProtocol.RateLimiter(100, 100, System.currentTimeMillis());
        boolean authenticated;
        boolean closed;

        Session(RemoteConnection connection) {
            this.connection = connection;
        }
    }

    GenesisBridgeExtension(GenesisBridgeDefinition definition, ControllerHost host) {
        super(definition, host);
        this.host = host;
    }

    @Override
    public void init() {
        Preferences prefs = host.getPreferences();
        testOps = prefs.getBooleanSetting("Enable test operations (transport, arm, monitor) - UNSAFE", "Testing", false);
        testOps.markInterested();
        debugLog = prefs.getBooleanSetting("Debug log file in %TEMP% (no payloads, no secrets)", "Diagnostics", false);
        debugLog.markInterested();
        SettableStringValue uuidSetting = prefs.getStringSetting("GENESIS device UUID (restart extension after change)",
                "Device", 36, DEFAULT_DEVICE_UUID);
        uuidSetting.markInterested();
        UUID deviceUuid;
        try {
            deviceUuid = UUID.fromString(uuidSetting.get().trim());
        } catch (RuntimeException e) {
            host.errorln("GENESIS Bridge: invalid device UUID preference, using default");
            deviceUuid = UUID.fromString(DEFAULT_DEVICE_UUID);
        }

        deferred.add(new ArrayList<>()); // index 0 unused: slots are 1-based
        mailboxQueue.add(new ArrayDeque<>()); // index 0 unused
        for (int k = 1; k <= BridgeProtocol.SLOTS; k++) {
            mailboxQueue.add(new ArrayDeque<>());
            mailboxTrack[k] = -1;
            slotTrack[k] = host.getDocumentState().getStringSetting("Slot " + k + " track", "GENESIS instances", 64, "");
            slotTrack[k].markInterested();
            deferred.add(new ArrayList<>());
        }

        transport = host.createTransport();
        transport.isPlaying().markInterested();
        transport.playPosition().markInterested();
        transport.timeSignature().numerator().markInterested();
        transport.timeSignature().denominator().markInterested();
        transport.playPosition().addValueObserver((DoubleValueChangedCallback) this::onPosition);
        transport.isPlaying().addValueObserver((BooleanValueChangedCallback) this::onPlaying);

        tracks = host.createTrackBank(TRACKS, 0, 0, true);
        for (int i = 0; i < TRACKS; i++) {
            final int t = i;
            track[i] = (Track) tracks.getItemAt(i); // getTrack(int) is deprecated in 6.1.7
            paramIds.add(new HashSet<>());
            values.add(new HashMap<>());
            track[i].exists().markInterested();
            track[i].name().markInterested();
            track[i].arm().markInterested();
            track[i].monitorMode().markInterested();
            deviceBank[i] = track[i].createDeviceBank(2);
            deviceBank[i].setDeviceMatcher(host.createBitwigDeviceMatcher(deviceUuid));
            deviceBank[i].itemCount().markInterested();
            device[i] = deviceBank[i].getDevice(0);
            device[i].exists().markInterested();
            device[i].name().markInterested();
            device[i].addDirectParameterIdObserver(raw -> {
                Set<String> ids = new HashSet<>();
                for (String id : (String[]) raw) {
                    ids.add(id);
                }
                paramIds.set(t, ids);
            });
            device[i].addDirectParameterNormalizedValueObserver((id, value) -> onDirectValue(t, id, value));
        }

        RemoteSocket socket = host.createRemoteConnection("GENESIS Bridge", DEFAULT_PORT);
        socket.setClientConnectCallback(this::accept);
        host.println("GENESIS Bridge: listening (requested TCP " + DEFAULT_PORT + "); authentication required");
    }

    // ---- transport / device observers ------------------------------------------------------
    private double barBeats() {
        int num = transport.timeSignature().numerator().get();
        int den = transport.timeSignature().denominator().get();
        return num > 0 && den > 0 ? num * 4.0 / den : 4.0;
    }

    private void onPosition(double beat) {
        long bar = (long) Math.floor(beat / barBeats() + 1e-9);
        if (bar != lastBar) {
            boolean crossed = lastBar != Long.MIN_VALUE && transport.isPlaying().get();
            lastBar = bar;
            if (crossed) {
                applyDeferred();
            }
        }
    }

    private void onPlaying(boolean playing) {
        if (!playing) {
            return;
        }
        // Playback starting exactly on a bar line: the device swaps there (host 2026-12-10).
        double beat = transport.playPosition().get();
        double phase = beat / barBeats();
        if (Math.abs(phase - Math.rint(phase)) < 1e-3) {
            applyDeferred();
        }
    }

    private void applyDeferred() {
        for (int k = 1; k <= BridgeProtocol.SLOTS; k++) {
            if (deferred.get(k).isEmpty()) {
                continue;
            }
            if (!mailboxQueue.get(k).isEmpty()) {
                continue; // the bank is still being written: apply its parameters at the bar after
            }
            int t = resolve(k).track;
            if (t >= 0) {
                for (ParamWrite w : deferred.get(k)) {
                    device[t].setDirectParameterValueNormalized(w.directId(), w.value(), 1);
                }
            }
            debug("deferred params applied slot=" + k + " count=" + deferred.get(k).size() + " resolved=" + (t >= 0));
            deferred.get(k).clear();
        }
    }

    private void onDirectValue(int t, String id, double value) {
        for (int r = 0; r < REVERT_IDS.length; r++) {
            if (REVERT_IDS[r].equals(id)) {
                if (value >= 0.5 && revertLevel[t][r] < 0.5) {
                    revertEdges[t]++; // rising edge, same rule as the device (spec §2.2)
                }
                revertLevel[t][r] = value;
            }
        }
        for (int a = 0; a < PRESS_IDS.length; a++) {
            for (int r = 0; r < 2; r++) {
                if (PRESS_IDS[a][r].equals(id)) {
                    if (value >= 0.5 && pressLevel[t][a][r] < 0.5) {
                        pressEdges[t][a]++; // rising edge: one press (spec §2.2)
                    }
                    pressLevel[t][a][r] = value;
                }
            }
        }
        if (id.startsWith("CONTENTS/")) {
            String key = id.substring("CONTENTS/".length());
            for (String v : VALUE_IDS) {
                if (v.equals(key)) {
                    values.get(t).put(key, value);
                }
            }
        }
    }

    // ---- slot resolution (T23) --------------------------------------------------------------
    record Resolution(int track, String problem, int devices) {
    }

    Resolution resolve(int slot) {
        String name = slotTrack[slot].get() == null ? "" : slotTrack[slot].get().trim();
        if (name.isEmpty()) {
            return new Resolution(-1, "slot_unbound", 0);
        }
        for (int k = 1; k <= BridgeProtocol.SLOTS; k++) {
            if (k != slot && name.equals(slotTrack[k].get() == null ? "" : slotTrack[k].get().trim())) {
                return new Resolution(-1, "track_bound_to_two_slots", 0);
            }
        }
        int found = -1;
        int count = 0;
        for (int i = 0; i < TRACKS; i++) {
            if (track[i].exists().get() && name.equals(track[i].name().get())) {
                found = i;
                count++;
            }
        }
        if (count == 0) {
            return new Resolution(-1, "track_not_found", 0);
        }
        if (count > 1) {
            return new Resolution(-1, "track_name_ambiguous", 0);
        }
        int devices = deviceBank[found].itemCount().get();
        if (devices == 0 || !device[found].exists().get()) {
            return new Resolution(-1, "device_not_found", devices);
        }
        if (devices > 1) {
            return new Resolution(-1, "device_ambiguous", devices);
        }
        return new Resolution(found, null, devices);
    }

    // ---- connections ---------------------------------------------------------------------------
    private void accept(RemoteConnection connection) {
        if (sessions.size() >= MAX_CONNECTIONS) {
            debug("connection refused: limit");
            connection.disconnect();
            return;
        }
        Session s = new Session(connection);
        sessions.add(s);
        connection.setDisconnectCallback(() -> close(s, null));
        connection.setReceiveCallback(data -> receive(s, data));
        host.scheduleTask(() -> {
            if (!s.authenticated) {
                close(s, "hello_timeout");
            }
        }, HELLO_TIMEOUT_MS);
    }

    private void close(Session s, String reason) {
        if (s.closed) {
            return;
        }
        s.closed = true;
        s.authenticated = false;
        sessions.remove(s);
        if (reason != null) {
            debug("disconnect: " + reason);
            try {
                s.connection.disconnect();
            } catch (RuntimeException ignored) {
                // already gone
            }
        }
    }

    private void receive(Session s, byte[] data) {
        if (s.closed) {
            return;
        }
        long now = System.currentTimeMillis();
        Message m = null;
        try {
            if (!s.limiter.allow(now)) {
                throw new Rejected("rate_limited");
            }
            m = BridgeProtocol.parse(data);
            if (!s.authenticated) {
                hello(s, m, now);
                return;
            }
            final Message msg = m;
            // Same execution path as the host-tested spike build (scheduleTask, FIFO).
            host.scheduleTask(() -> execute(s, msg), 0);
        } catch (Rejected e) {
            rejected++;
            send(s, BridgeProtocol.error(m, e.code));
            // Protocol violations end the session; nothing more is accepted from it.
            close(s, e.code);
        }
    }

    private void hello(Session s, Message m, long now) throws Rejected {
        if (authGuard.blocked(now)) {
            throw new Rejected("auth_locked");
        }
        String presented = BridgeProtocol.helloToken(m);
        String expected = TokenFile.read();
        if (expected == null) {
            authGuard.failed(now);
            throw new Rejected("service_token_unavailable");
        }
        if (!BridgeProtocol.tokenMatches(presented, expected)) {
            authGuard.failed(now);
            throw new Rejected("auth_failed");
        }
        authGuard.succeeded();
        s.authenticated = true;
        send(s, new BridgeProtocol.Json().put("seq", m.seq()).put("op", "H").put("ok", true)
                .put("proto", BridgeProtocol.PROTOCOL_VERSION).put("slots", BridgeProtocol.SLOTS)
                .put("testOps", testOps.get()).line());
        debug("session authenticated");
    }

    private void execute(Session s, Message m) {
        if (s.closed || !s.authenticated) {
            return;
        }
        try {
            switch (m.op()) {
                case 'N' -> inject(s, m);
                case 'P' -> params(s, m);
                case 'C' -> {
                    int slot = BridgeProtocol.slot(m);
                    deferred.get(slot).clear();
                    send(s, BridgeProtocol.reply(m, true));
                }
                case 'Q' -> send(s, status(m));
                case 'T' -> testOp(s, m);
                default -> throw new Rejected("unknown_op");
            }
        } catch (Rejected e) {
            rejected++;
            send(s, BridgeProtocol.error(m, e.code));
        } catch (RuntimeException e) {
            rejected++;
            host.errorln("GENESIS Bridge: op " + m.op() + " failed: " + e.getClass().getSimpleName());
            send(s, BridgeProtocol.error(m, "internal"));
        }
    }

    private void inject(Session s, Message m) throws Rejected {
        int slot = BridgeProtocol.slot(m);
        int[] pairs = BridgeProtocol.notePairs(m); // validated completely before any queueing
        Resolution r = resolve(slot);
        if (r.track() < 0) {
            throw new Rejected(r.problem());
        }
        if (!paramIds.get(r.track()).contains(MB_SEQ)) {
            throw new Rejected("device_without_mailbox"); // an older GENESIS build: Install / Update
        }
        ArrayDeque<Integer> q = mailboxQueue.get(slot);
        if (pairs.length >= 2 && pairs[1] == BridgeProtocol.OP_BEGIN) {
            q.clear(); // a new frame (or a retraction) supersedes symbols still queued for this slot
        }
        if (mailboxTrack[slot] != r.track()) {
            q.clear();
            mailboxTrack[slot] = r.track();
        }
        for (int i = 0; i < pairs.length; i += 2) {
            q.add(pairs[i] + 128 * pairs[i + 1]); // key + 128 * velocity, both validated 0..127 / 1..127
        }
        injected += pairs.length / 2;
        schedulePump();
        send(s, new BridgeProtocol.Json().put("seq", m.seq()).put("op", "N").put("ok", true)
                .put("symbols", pairs.length / 2).put("queued", q.size()).line());
    }

    private void schedulePump() {
        if (!pumpScheduled) {
            pumpScheduled = true;
            host.scheduleTask(this::pump, MAILBOX_PACE_MS);
        }
    }

    /** One mailbox batch per slot: data first, then the checksum, then the new sequence number. */
    private void pump() {
        pumpScheduled = false;
        boolean more = false;
        for (int k = 1; k <= BridgeProtocol.SLOTS; k++) {
            ArrayDeque<Integer> q = mailboxQueue.get(k);
            if (q.isEmpty()) {
                continue;
            }
            int t = resolve(k).track();
            if (t < 0 || t != mailboxTrack[k]) {
                debug("mailbox dropped slot=" + k + " symbols=" + q.size() + " (slot no longer resolves)");
                q.clear();
                continue;
            }
            int[] data = new int[MAILBOX_SIZE];
            for (int i = 0; i < MAILBOX_SIZE && !q.isEmpty(); i++) {
                data[i] = q.poll();
            }
            int seq = BridgeProtocol.nextMailboxSeq(mailboxSeq[t]);
            int[] ck = BridgeProtocol.mailboxCheck(seq, data);
            for (int i = 0; i < MAILBOX_SIZE; i++) {
                device[t].setDirectParameterValueNormalized("CONTENTS/bank.mailbox.d" + i,
                        BridgeProtocol.intNormalized(data[i], 16383), 1);
            }
            device[t].setDirectParameterValueNormalized(MB_CK_A, BridgeProtocol.intNormalized(ck[0], 16383), 1);
            device[t].setDirectParameterValueNormalized(MB_CK_B, BridgeProtocol.intNormalized(ck[1], 16383), 1);
            device[t].setDirectParameterValueNormalized(MB_SEQ, BridgeProtocol.intNormalized(seq, 255), 1);
            mailboxSeq[t] = seq;
            batches++;
            more |= !q.isEmpty();
        }
        if (more) {
            schedulePump();
        }
    }

    private void params(Session s, Message m) throws Rejected {
        ParamMessage p = BridgeProtocol.params(m);
        Resolution r = resolve(p.slot());
        if (r.track() < 0) {
            throw new Rejected(r.problem());
        }
        Set<String> known = paramIds.get(r.track());
        for (ParamWrite w : p.writes()) {
            if (!known.contains(w.directId())) {
                throw new Rejected("unknown_param"); // nothing written: all-or-nothing
            }
        }
        if (p.atNextBar()) {
            deferred.get(p.slot()).clear(); // latest delivery wins, like the bank
            deferred.get(p.slot()).addAll(p.writes());
        } else {
            for (ParamWrite w : p.writes()) {
                device[r.track()].setDirectParameterValueNormalized(w.directId(), w.value(), 1);
            }
        }
        send(s, new BridgeProtocol.Json().put("seq", m.seq()).put("op", "P").put("ok", true)
                .put("writes", p.writes().size()).put("deferred", p.atNextBar()).line());
    }

    private String status(Message m) {
        StringBuilder slots = new StringBuilder("[");
        for (int k = 1; k <= BridgeProtocol.SLOTS; k++) {
            Resolution r = resolve(k);
            BridgeProtocol.Json j = new BridgeProtocol.Json().put("slot", k)
                    .put("track", slotTrack[k].get()).put("trackIndex", r.track()).put("ready", r.track() >= 0).put("problem", r.problem())
                    .put("devices", r.devices()).put("deferred", deferred.get(k).size())
                    .put("queued", mailboxQueue.get(k).size())
                    .put("revertEdges", r.track() >= 0 ? revertEdges[r.track()] : -1)
                    .put("paramIds", r.track() >= 0 ? paramIds.get(r.track()).size() : 0);
            if (r.track() >= 0) {
                int[] e = pressEdges[r.track()];
                j.raw("presses", "[" + e[0] + "," + e[1] + "," + e[2] + "]");
                BridgeProtocol.Json vals = new BridgeProtocol.Json();
                for (Map.Entry<String, Double> en : values.get(r.track()).entrySet()) {
                    vals.put(en.getKey(), en.getValue()); // keys are the fixed VALUE_IDS above
                }
                j.raw("values", vals.object());
            }
            if (k > 1) {
                slots.append(',');
            }
            slots.append(j.object());
        }
        slots.append(']');
        return new BridgeProtocol.Json().put("seq", m.seq()).put("op", "Q").put("ok", true)
                .put("proto", BridgeProtocol.PROTOCOL_VERSION).put("playing", transport.isPlaying().get())
                .put("beat", transport.playPosition().get()).put("barBeats", barBeats())
                .put("testOps", testOps.get()).put("symbols", injected).put("rejected", rejected)
                .raw("slots", slots.toString()).line();
    }

    /**
     * Test-only (preference, default off): 'T' + sub-op. 'p' play, 's' stop, 'J' + double beat
     * (seek via play-start marker), 'a' + slot + byte (arm), 'm' + slot + byte (0 OFF, 1 AUTO, 2 ON),
     * 'L' + byte enable + double start + double duration (arranger loop).
     */
    private void testOp(Session s, Message m) throws Rejected {
        if (!testOps.get()) {
            throw new Rejected("test_ops_disabled");
        }
        if (m.bodyLength() < 1) {
            throw new Rejected("bad_message");
        }
        ByteBuffer b = ByteBuffer.wrap(m.data(), 4, m.bodyLength() - 1);
        char sub = (char) (m.data()[3] & 0xFF);
        try {
            switch (sub) {
                case 'p' -> transport.play();
                case 's' -> transport.stop();
                case 'J' -> {
                    transport.playStartPosition().set(b.getDouble());
                    transport.jumpToPlayStartPosition();
                }
                case 'a', 'm' -> {
                    int slot = b.get() & 0xFF;
                    int value = b.get() & 0xFF;
                    if (slot < 1 || slot > BridgeProtocol.SLOTS) {
                        throw new Rejected("bad_slot");
                    }
                    Resolution r = resolve(slot);
                    if (r.track() < 0) {
                        throw new Rejected(r.problem());
                    }
                    if (sub == 'a') {
                        track[r.track()].arm().set(value != 0);
                    } else {
                        if (value > 2) {
                            throw new Rejected("bad_message");
                        }
                        track[r.track()].monitorMode().set(new String[] {"OFF", "AUTO", "ON"}[value]);
                    }
                }
                case 'L' -> {
                    boolean on = b.get() != 0;
                    transport.arrangerLoopStart().set(b.getDouble());
                    transport.arrangerLoopDuration().set(b.getDouble());
                    transport.isArrangerLoopEnabled().set(on);
                }
                default -> throw new Rejected("bad_message");
            }
        } catch (java.nio.BufferUnderflowException e) {
            throw new Rejected("bad_message");
        }
        send(s, BridgeProtocol.reply(m, true));
    }

    private void send(Session s, String line) {
        try {
            s.connection.send(line.getBytes(StandardCharsets.UTF_8));
        } catch (RuntimeException e) {
            host.errorln("GENESIS Bridge: reply failed: " + e.getClass().getSimpleName());
        }
    }

    /** Off by default. Never logs payloads, tokens or musical content. */
    private void debug(String line) {
        if (debugLog == null || !debugLog.get()) {
            return;
        }
        try {
            Files.writeString(Path.of(System.getProperty("java.io.tmpdir"), "genesis-bridge.log"),
                    System.currentTimeMillis() + " " + line + System.lineSeparator(),
                    java.nio.file.StandardOpenOption.CREATE, java.nio.file.StandardOpenOption.APPEND);
        } catch (Exception ignored) {
            // diagnostics must never disturb the bridge
        }
    }

    @Override
    public void flush() {
    }

    @Override
    public void exit() {
        for (Session s : new ArrayList<>(sessions)) {
            close(s, "exit");
        }
        host.println("GENESIS Bridge: exit");
    }
}
