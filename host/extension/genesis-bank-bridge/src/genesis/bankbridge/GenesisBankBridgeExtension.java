package genesis.bankbridge;

import java.nio.ByteBuffer;
import java.nio.charset.StandardCharsets;
import java.util.UUID;

import com.bitwig.extension.controller.ControllerExtension;
import com.bitwig.extension.controller.api.ControllerHost;
import com.bitwig.extension.controller.api.CursorDeviceFollowMode;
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
 *   <li>P1: 'D' + big-endian double sets "rhythm.density" of the selected GENESIS Bank
 *       Spike through {@code Device.createSpecificBitwigDevice(UUID).createParameter(id)}.
 *       This tests the parameter-by-id path.</li>
 * </ul>
 *
 * 'H' + "GENESIS-BANK-1" must open each connection. 'Q' replies with counters and
 * the transport position. Nothing here is host-verified.
 */
final class GenesisBankBridgeExtension extends ControllerExtension {
    static final UUID BANK_SPIKE_UUID = UUID.fromString("a04bdace-5d4a-50ad-adb1-f37deca4904c");
    static final String HELLO = "GENESIS-BANK-1";
    static final int DEFAULT_PORT = 58017;

    private final ControllerHost host;
    private NoteInput noteInput;
    private Transport transport;
    private PinnableCursorDevice cursorDevice;
    private Parameter density;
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

        CursorTrack track = host.createCursorTrack("GENESIS_BANK_TRACK", "GENESIS Bank", 0, 0, true);
        cursorDevice = track.createCursorDevice("GENESIS_BANK_DEVICE", "GENESIS Bank device", 0,
                CursorDeviceFollowMode.FOLLOW_SELECTION);
        cursorDevice.name().markInterested();
        SpecificBitwigDevice specific = cursorDevice.createSpecificBitwigDevice(BANK_SPIKE_UUID);
        density = specific.createParameter("rhythm.density");
        density.exists().markInterested();
        density.name().markInterested();
        density.value().markInterested();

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
            density.value().set(value);
            reply(connection, "density-set " + value + " " + status());
        } else {
            reply(connection, "density-missing " + status());
        }
    }

    private String status() {
        return "port=" + port
                + " symbols=" + symbols
                + " rejected=" + rejectedMessages
                + " playing=" + transport.isPlaying().get()
                + " beat=" + transport.playPosition().get()
                + " device=\"" + cursorDevice.name().get() + "\""
                + " densityExists=" + density.exists().get()
                + " density=" + density.value().get();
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
