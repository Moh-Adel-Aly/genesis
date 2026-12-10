package genesis.bankbridge;

import java.nio.ByteBuffer;
import java.nio.charset.StandardCharsets;
import java.util.UUID;

import com.bitwig.extension.controller.ControllerExtension;
import com.bitwig.extension.controller.api.ControllerHost;
import com.bitwig.extension.controller.api.CursorDeviceFollowMode;
import com.bitwig.extension.controller.api.CursorRemoteControlsPage;
import com.bitwig.extension.controller.api.CursorTrack;
import com.bitwig.extension.controller.api.MidiIn;
import com.bitwig.extension.controller.api.NoteInput;
import com.bitwig.extension.controller.api.Parameter;
import com.bitwig.extension.controller.api.PinnableCursorDevice;
import com.bitwig.extension.controller.api.RemoteConnection;
import com.bitwig.extension.controller.api.RemoteSocket;
import com.bitwig.extension.controller.api.SpecificBitwigDevice;
import com.bitwig.extension.controller.api.Transport;

/**
 * Spike B write paths, all through the official Controller API (no Patchbay):
 *
 * <ul>
 *   <li>M1: the extension's MIDI input port (any loopMIDI port) feeds the note input
 *       "GENESIS Bank". A track that uses it as its input passes the notes to the
 *       GENESIS Bank Spike device.</li>
 *   <li>M2: a TCP client (tests/host/bank_writer.py --tcp) sends length-prefixed
 *       messages. 'N' + (key, velocity) pairs are injected into the same note input
 *       with {@link NoteInput#sendRawMidiEvent(int, int, int)} as note-on/note-off pairs.</li>
 *   <li>P1: 'D' + big-endian double sets density of the selected GENESIS Bank Spike with
 *       {@code Device.setDirectParameterValueNormalized("CONTENTS/rhythm.density", v, 1)}.
 *       {@code createSpecificBitwigDevice(UUID).createParameter("rhythm.density")} is used
 *       for reading only: its set() is ignored on the host (2026-12-10).</li>
 * </ul>
 *
 * 'H' + "GENESIS-BANK-1" must open each connection. 'Q' replies with counters and
 * the transport position. Host-verified 2026-12-10 (docs/host-matrix.md §6.5, §6.6).
 */
final class GenesisBankBridgeExtension extends ControllerExtension {
    static final UUID BANK_SPIKE_UUID = UUID.fromString("a04bdace-5d4a-50ad-adb1-f37deca4904c");
    static final String HELLO = "GENESIS-BANK-1";
    static final int DEFAULT_PORT = 58017;
    static final String DENSITY_DIRECT_ID = "CONTENTS/rhythm.density";

    private final ControllerHost host;
    private NoteInput noteInput;
    private Transport transport;
    private PinnableCursorDevice cursorDevice;
    private CursorTrack track;
    private Parameter density;
    // P1 diagnostics (host 2026-12-10): candidate ids, the remote-controls page and the
    // host's own list of direct parameter ids.
    static final String[] CANDIDATE_IDS = {"rhythm.density", "CONTENTS/rhythm.density", "density", "Density"};
    private final Parameter[] candidates = new Parameter[CANDIDATE_IDS.length];
    private CursorRemoteControlsPage remotePage;
    private volatile String[] directIds = new String[0];
    private long symbols;
    private long rejectedMessages;
    private int port;

    GenesisBankBridgeExtension(GenesisBankBridgeDefinition definition, ControllerHost host) {
        super(definition, host);
        this.host = host;
    }

    @Override
    public void init() {
        MidiIn in = host.getMidiInPort(0);
        noteInput = in.createNoteInput("GENESIS Bank", "80????", "90????");
        noteInput.setShouldConsumeEvents(true);

        transport = host.createTransport();
        transport.playPosition().markInterested();
        transport.isPlaying().markInterested();

        track = host.createCursorTrack("GENESIS_BANK_TRACK", "GENESIS Bank", 0, 0, true);
        cursorDevice = track.createCursorDevice("GENESIS_BANK_DEVICE", "GENESIS Bank device", 0,
                CursorDeviceFollowMode.FOLLOW_SELECTION);
        cursorDevice.name().markInterested();
        track.arm().markInterested();
        track.monitorMode().markInterested();
        track.name().markInterested();
        transport.isArrangerLoopEnabled().markInterested();
        transport.arrangerLoopStart().markInterested();
        transport.arrangerLoopDuration().markInterested();
        transport.playStartPosition().markInterested();
        track.arm().addValueObserver((com.bitwig.extension.callback.BooleanValueChangedCallback) armed -> debug("track arm -> " + armed));
        SpecificBitwigDevice specific = cursorDevice.createSpecificBitwigDevice(BANK_SPIKE_UUID);
        density = specific.createParameter("rhythm.density");
        density.exists().markInterested();
        density.name().markInterested();
        density.value().markInterested();
        for (int i = 0; i < CANDIDATE_IDS.length; i++) {
            Parameter c = i == 0 ? density : specific.createParameter(CANDIDATE_IDS[i]);
            c.exists().markInterested();
            c.name().markInterested();
            c.value().markInterested();
            c.displayedValue().markInterested();
            candidates[i] = c;
        }
        remotePage = cursorDevice.createCursorRemoteControlsPage(8);
        remotePage.pageNames().markInterested();
        for (int i = 0; i < 8; i++) {
            Parameter r = remotePage.getParameter(i);
            r.exists().markInterested();
            r.name().markInterested();
            r.value().markInterested();
            r.displayedValue().markInterested();
        }
        cursorDevice.addDirectParameterIdObserver(raw -> {
            String[] ids = (String[]) raw;
            directIds = ids;
            debug("direct ids (" + ids.length + "): " + String.join(", ", ids));
        });
        cursorDevice.addDirectParameterNameObserver(64, (id, name) -> debug("direct name " + id + " = " + name));
        cursorDevice.addDirectParameterNormalizedValueObserver((id, value) -> debug("direct value " + id + " = " + value));

        RemoteSocket socket = host.createRemoteConnection("GENESIS Bank Bridge", DEFAULT_PORT);
        port = socket.getPort();
        socket.setClientConnectCallback(this::accept);
        host.println("GENESIS Bank Bridge: TCP port " + port + " (requested " + DEFAULT_PORT + ")");
    }

    private void accept(RemoteConnection connection) {
        final boolean[] authorised = {false};
        debug("accept " + connection);
        connection.setReceiveCallback(data -> {
            debug("recv len=" + data.length + " op=" + (data.length > 0 ? (char) (data[0] & 0xFF) : '-') + " auth=" + authorised[0]);
            if (data.length == 0) {
                return;
            }
            char op = (char) (data[0] & 0xFF);
            if (!authorised[0]) {
                String hello = new String(data, 1, data.length - 1, StandardCharsets.US_ASCII);
                if (op == 'H' && HELLO.equals(hello)) {
                    authorised[0] = true;
                } else {
                    rejectedMessages++;
                    connection.disconnect();
                }
                return;
            }
            // Host 2026-12-10: callbacks already run on the "Control Surface Session" thread
            // (debug log). The dropped connections were caused by a lost hello (sent before
            // this callback was installed), not by threading; scheduleTask is kept only
            // because it is the build that was host-tested. Clients must wait after connect.
            host.scheduleTask(() -> {
                try {
                    switch (op) {
                        case 'N' -> inject(data, true);
                        case 'n' -> inject(data, false);
                        case 'D' -> setDensity(connection, data);
                        case 'Q' -> reply(connection, status());
                        case 'd' -> setCandidate(connection, data);
                        case 'r' -> setRemote(connection, data);
                        case 'x' -> setDirect(connection, data);
                        case 'T' -> transportOp(connection, data);
                        default -> rejectedMessages++;
                    }
                    debug("op " + op + " done");
                } catch (Throwable e) {
                    debug("op " + op + " failed: " + e);
                    host.errorln("GENESIS Bank Bridge: op " + op + " failed: " + e);
                }
            }, 0);
        });
    }

    /** Spike debug log (host test 2026-12-10): %TEMP%\\genesis-bank-bridge.log */
    private static void debug(String line) {
        try {
            java.nio.file.Files.writeString(
                    java.nio.file.Path.of(System.getProperty("java.io.tmpdir"), "genesis-bank-bridge.log"),
                    System.currentTimeMillis() + " " + Thread.currentThread().getName() + " " + line + System.lineSeparator(),
                    java.nio.file.StandardOpenOption.CREATE, java.nio.file.StandardOpenOption.APPEND);
        } catch (Throwable ignored) {
        }
    }

    private void inject(byte[] data, boolean withNoteOff) {
        if ((data.length - 1) % 2 != 0) {
            rejectedMessages++;
            return;
        }
        for (int i = 1; i + 1 < data.length; i += 2) {
            int key = data[i] & 0xFF;
            int velocity = data[i + 1] & 0xFF;
            if (key > 127 || velocity < 1 || velocity > 127) {
                rejectedMessages++;
                return;
            }
        }
        for (int i = 1; i + 1 < data.length; i += 2) {
            int key = data[i] & 0xFF;
            noteInput.sendRawMidiEvent(0x90, key, data[i + 1] & 0xFF);
            if (withNoteOff) {
                noteInput.sendRawMidiEvent(0x80, key, 0);
            }
            symbols++;
        }
    }

    private void setDensity(RemoteConnection connection, byte[] data) {
        if (data.length != 9) {
            rejectedMessages++;
            return;
        }
        double value = ByteBuffer.wrap(data, 1, 8).getDouble();
        if (!(value >= 0.0 && value <= 1.0)) {
            rejectedMessages++;
            return;
        }
        if (density.exists().get()) {
            // Host 2026-12-10: Parameter.value().set() on the SpecificBitwigDevice parameter
            // is ignored for this Nitro device (reads work, writes do not). The direct
            // parameter path works and is bar-audible; the host id carries "CONTENTS/".
            cursorDevice.setDirectParameterValueNormalized(DENSITY_DIRECT_ID, value, 1);
            reply(connection, "density-set " + value + " " + status());
        } else {
            reply(connection, "density-missing " + status());
        }
    }

    /** 'd' + index byte + big-endian double: set candidate parameter i. */
    private void setCandidate(RemoteConnection connection, byte[] data) {
        if (data.length != 10 || data[1] < 0 || data[1] >= candidates.length) { rejectedMessages++; return; }
        double v = ByteBuffer.wrap(data, 2, 8).getDouble();
        candidates[data[1]].value().set(v);
        debug("candidate " + CANDIDATE_IDS[data[1]] + " set " + v);
        reply(connection, "candidate-set " + CANDIDATE_IDS[data[1]] + " " + v + " " + status());
    }

    /** 'r' + slot byte + big-endian double: set remote-control slot i of the selected page. */
    private void setRemote(RemoteConnection connection, byte[] data) {
        if (data.length != 10 || data[1] < 0 || data[1] >= 8) { rejectedMessages++; return; }
        double v = ByteBuffer.wrap(data, 2, 8).getDouble();
        remotePage.getParameter(data[1]).value().set(v);
        debug("remote " + data[1] + " set " + v);
        reply(connection, "remote-set " + data[1] + " " + v + " " + status());
    }

    /** 'x' + big-endian double + UTF-8 id: Device.setDirectParameterValueNormalized(id, v, 1). */
    private void setDirect(RemoteConnection connection, byte[] data) {
        if (data.length < 10) { rejectedMessages++; return; }
        double v = ByteBuffer.wrap(data, 1, 8).getDouble();
        String id = new String(data, 9, data.length - 9, StandardCharsets.UTF_8);
        cursorDevice.setDirectParameterValueNormalized(id, v, 1);
        debug("direct set " + id + " " + v);
        reply(connection, "direct-set " + id + " " + v + " " + status());
    }

    /**
     * Test-only transport control (host stress tests 2026-12-10): 'T' + sub-op.
     * 'p' play, 's' stop, 'j' + double beat setPosition, 'J' + double beat seek via play-start marker, 'a' + byte arm the cursor track,
     * 'm' + byte monitor mode (0 OFF, 1 AUTO, 2 ON),
     * 'L' + byte enable + double start + double duration (beats) arranger loop.
     */
    private void transportOp(RemoteConnection connection, byte[] data) {
        if (data.length < 2) { rejectedMessages++; return; }
        ByteBuffer b = ByteBuffer.wrap(data, 2, data.length - 2);
        char sub = (char) (data[1] & 0xFF);
        switch (sub) {
            case 'p' -> transport.play();
            case 's' -> transport.stop();
            case 'j' -> transport.setPosition(b.getDouble()); // ignored while playing (host 2026-12-10)
            case 'J' -> { // seek while playing: move the play-start marker and jump to it
                transport.playStartPosition().set(b.getDouble());
                transport.jumpToPlayStartPosition();
            }
            case 'a' -> track.arm().set(b.get() != 0);
            case 'm' -> track.monitorMode().set(new String[] {"OFF", "AUTO", "ON"}[b.get()]);
            case 'L' -> {
                boolean on = b.get() != 0;
                transport.arrangerLoopStart().set(b.getDouble());
                transport.arrangerLoopDuration().set(b.getDouble());
                transport.isArrangerLoopEnabled().set(on);
            }
            default -> { rejectedMessages++; return; }
        }
        debug("transport op " + sub);
        reply(connection, "transport-" + sub + " " + status());
    }

    private String status() {
        return "port=" + port
                + " symbols=" + symbols
                + " rejected=" + rejectedMessages
                + " playing=" + transport.isPlaying().get()
                + " beat=" + transport.playPosition().get()
                + " track=\"" + track.name().get() + "\" arm=" + track.arm().get()
                + " monitor=" + track.monitorMode().get()
                + " loop=" + transport.isArrangerLoopEnabled().get() + "@" + transport.arrangerLoopStart().get()
                + "+" + transport.arrangerLoopDuration().get()
                + " device=\"" + cursorDevice.name().get() + "\""
                + " densityExists=" + density.exists().get()
                + " density=" + density.value().get()
                + diagnostics();
    }

    private String diagnostics() {
        StringBuilder b = new StringBuilder();
        for (int i = 0; i < candidates.length; i++) {
            Parameter c = candidates[i];
            b.append(" | cand").append(i).append(' ').append(CANDIDATE_IDS[i])
                    .append(" exists=").append(c.exists().get())
                    .append(" name=\"").append(c.name().get()).append('"')
                    .append(" v=").append(c.value().get())
                    .append(" disp=\"").append(c.displayedValue().get()).append('"');
        }
        b.append(" | pages=").append(String.join("/", remotePage.pageNames().get()));
        for (int i = 0; i < 8; i++) {
            Parameter r = remotePage.getParameter(i);
            if (r.exists().get()) {
                b.append(" | rc").append(i).append(" \"").append(r.name().get()).append("\" v=")
                        .append(r.value().get()).append(" disp=\"").append(r.displayedValue().get()).append('"');
            }
        }
        b.append(" | directIds=").append(String.join(",", directIds));
        return b.toString();
    }

    private void reply(RemoteConnection connection, String text) {
        try {
            connection.send(text.getBytes(StandardCharsets.UTF_8));
        } catch (RuntimeException e) { // send(byte[]) declares no checked exception in the 6.1.7 jar
            host.errorln("GENESIS Bank Bridge: reply failed: " + e);
        }
    }

    @Override
    public void flush() {
    }

    @Override
    public void exit() {
        host.println("GENESIS Bank Bridge: exit (symbols=" + symbols + ")");
    }
}
