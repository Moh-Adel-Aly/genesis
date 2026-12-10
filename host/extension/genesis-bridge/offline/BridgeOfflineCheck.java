import java.lang.reflect.InvocationHandler;
import java.lang.reflect.Method;
import java.lang.reflect.Proxy;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.ArrayList;
import java.util.HashMap;
import java.util.HexFormat;
import java.util.List;
import java.util.Map;
import java.util.regex.Matcher;
import java.util.regex.Pattern;

import com.bitwig.extension.ExtensionDefinition;
import com.bitwig.extension.callback.BooleanValueChangedCallback;
import com.bitwig.extension.callback.ConnectionEstablishedCallback;
import com.bitwig.extension.callback.DataReceivedCallback;
import com.bitwig.extension.callback.DirectParameterNormalizedValueChangedCallback;
import com.bitwig.extension.callback.DoubleValueChangedCallback;
import com.bitwig.extension.callback.StringArrayValueChangedCallback;
import com.bitwig.extension.controller.ControllerExtension;
import com.bitwig.extension.controller.ControllerExtensionDefinition;
import com.bitwig.extension.controller.api.ControllerHost;
import com.bitwig.extension.controller.api.RemoteConnection;
import com.bitwig.extension.controller.api.Track;

/**
 * OFFLINE check of the GENESIS Bridge (simulated host, NOT Bitwig). Drives the real extension
 * classes through java.lang.reflect.Proxy stand-ins of the Controller API. A scenario file
 * (written by host/extension/offline_check_bridge.py with the service's own encoder) is replayed:
 *
 * <pre>
 * connect C | send C HEX | tick (run delayed tasks) | playing true|false | position BEAT
 * ids TRACK id,id,... | value TRACK ID V
 * </pre>
 *
 * Output: "midi SLOT STATUS D0 D1", "param TRACK ID VALUE", "reply C JSON", "disconnect C".
 * Simulated tracks: 0 "GEN A", 1 "GEN B", 2 "Dup", 3 "Dup" (name ambiguous), 4 "Two" (2 devices).
 * Document settings: Slot 1..4 track = GEN A, GEN B, Dup, Two.
 */
public final class BridgeOfflineCheck {
    static final String[] TRACK_NAMES = {"GEN A", "GEN B", "Dup", "Dup", "Two"};
    static final int[] DEVICE_COUNTS = {1, 1, 1, 1, 2};
    static final Map<String, Object> settings = new HashMap<>();
    static ConnectionEstablishedCallback connect;
    static final Map<String, DataReceivedCallback> receivers = new HashMap<>();
    static final Map<Integer, StringArrayValueChangedCallback> idObservers = new HashMap<>();
    static final Map<Integer, DirectParameterNormalizedValueChangedCallback> valueObservers = new HashMap<>();
    static final List<DoubleValueChangedCallback> positionObservers = new ArrayList<>();
    static final List<BooleanValueChangedCallback> playingObservers = new ArrayList<>();
    static final List<Runnable> delayed = new ArrayList<>();
    static final Map<String, Object> cache = new HashMap<>();
    static boolean playing;
    static double position;
    static final Pattern ITEM = Pattern.compile("getItemAt\\((\\d+)\\)");
    static final Pattern NOTE_INPUT = Pattern.compile("createNoteInput\\(GENESIS (\\d)");

    static int trackOf(String key) {
        Matcher m = ITEM.matcher(key);
        return m.find() ? Integer.parseInt(m.group(1)) : -1;
    }

    static Object value(String key, Class<?> type) {
        int t = trackOf(key);
        if (key.startsWith("setting:")) {
            Object v = settings.get(key.substring(8));
            if (v != null) {
                return v;
            }
        }
        if (key.endsWith(".isPlaying()")) return playing;
        if (key.endsWith(".playPosition()")) return position;
        if (key.endsWith(".numerator()") || key.endsWith(".denominator()")) return 4;
        if (t >= 0 && key.endsWith(".itemCount()")) return t < DEVICE_COUNTS.length ? DEVICE_COUNTS[t] : 0;
        if (t >= 0 && key.endsWith("getDevice(0).exists()")) return t < DEVICE_COUNTS.length;
        if (t >= 0 && key.endsWith(".name()")) return t < TRACK_NAMES.length ? TRACK_NAMES[t] : "";
        if (t >= 0 && key.endsWith(".exists()")) return t < TRACK_NAMES.length;
        if (type == boolean.class || type == Boolean.class) return false;
        if (type == int.class) return 0;
        if (type == double.class) return 0.0;
        if (type == String.class || type == Object.class) return "";
        return null;
    }

    static Object node(Class<?> type, String key) {
        String cacheKey = type.getName() + "@" + key;
        Object existing = cache.get(cacheKey);
        if (existing != null) {
            return existing;
        }
        InvocationHandler h = (proxy, method, args) -> invoke(proxy, type, key, method, args);
        Object p = Proxy.newProxyInstance(BridgeOfflineCheck.class.getClassLoader(), new Class<?>[] {type}, h);
        cache.put(cacheKey, p);
        return p;
    }

    static String argsKey(Object[] args) {
        if (args == null) return "";
        StringBuilder b = new StringBuilder();
        for (Object a : args) {
            if (b.length() > 0) b.append(',');
            if (a instanceof Object[] arr) {
                b.append(String.join("|", java.util.Arrays.stream(arr).map(String::valueOf).toList()));
            } else if (a == null || a instanceof String || a instanceof Number || a instanceof Boolean
                    || a instanceof java.util.UUID) {
                b.append(a);
            } else {
                b.append("obj");
            }
        }
        return b.toString();
    }

    static Object invoke(Object proxy, Class<?> type, String key, Method method, Object[] args) {
        String name = method.getName();
        switch (name) {
            case "hashCode": return System.identityHashCode(proxy);
            case "equals": return proxy == args[0];
            case "toString": return "stub " + key;
            case "setClientConnectCallback": connect = (ConnectionEstablishedCallback) args[0]; return null;
            case "setReceiveCallback": receivers.put(key, (DataReceivedCallback) args[0]); return null;
            case "send":
                System.out.print("reply " + key.substring(5) + " " + new String((byte[]) args[0], StandardCharsets.UTF_8));
                return null;
            case "disconnect": System.out.println("disconnect " + key.substring(5)); return null;
            case "sendRawMidiEvent": {
                Matcher m = NOTE_INPUT.matcher(key);
                System.out.println("midi " + (m.find() ? m.group(1) : "?") + " " + args[0] + " " + args[1] + " " + args[2]);
                return null;
            }
            case "setDirectParameterValueNormalized":
                System.out.println("param " + trackOf(key) + " " + args[0] + " " + args[1]);
                return null;
            case "addDirectParameterIdObserver":
                idObservers.put(trackOf(key), (StringArrayValueChangedCallback) args[0]); return null;
            case "addDirectParameterNormalizedValueObserver":
                valueObservers.put(trackOf(key), (DirectParameterNormalizedValueChangedCallback) args[0]); return null;
            case "addValueObserver":
                if (args[0] instanceof DoubleValueChangedCallback d && key.endsWith(".playPosition()")) positionObservers.add(d);
                if (args[0] instanceof BooleanValueChangedCallback b && key.endsWith(".isPlaying()")) playingObservers.add(b);
                return null;
            case "scheduleTask":
                if (args.length == 2 && args[0] instanceof Runnable r) {
                    if (((Number) args[1]).longValue() == 0) r.run(); else delayed.add(r);
                }
                return null;
            case "getStringSetting": case "getBooleanSetting":
                return node(method.getReturnType(), "setting:" + args[0]);
            default:
        }
        Class<?> rt = method.getReturnType();
        if (name.equals("getItemAt") && key.contains("createTrackBank")) {
            rt = Track.class; // erased Bank item type
        }
        if (rt == void.class) return null;
        if (name.equals("get") || name.startsWith("getAs")) return value(key, rt);
        if (rt.isInterface()) return node(rt, key + "." + name + "(" + argsKey(args) + ")");
        return value(key + "." + name + "()", rt);
    }

    public static void main(String[] args) throws Exception {
        settings.put("Slot 1 track", "GEN A");
        settings.put("Slot 2 track", "GEN B");
        settings.put("Slot 3 track", "Dup");
        settings.put("Slot 4 track", "Two");
        settings.put("GENESIS device UUID (restart extension after change)", "a04bdace-5d4a-50ad-adb1-f37deca4904c");
        if (args.length > 1 && args[1].equals("testops")) {
            settings.put("Enable test operations (transport, arm, monitor) - UNSAFE", true);
        }
        ControllerExtensionDefinition definition = null;
        for (ExtensionDefinition d : java.util.ServiceLoader.load(ExtensionDefinition.class)) {
            definition = (ControllerExtensionDefinition) d;
        }
        ControllerHost host = (ControllerHost) node(ControllerHost.class, "root");
        ControllerExtension extension = definition.createInstance(host);
        extension.init();
        for (String line : Files.readAllLines(Path.of(args[0]))) {
            String[] w = line.trim().split(" ", 3);
            switch (w[0]) {
                case "" -> { }
                case "connect" -> connect.connectionEstablished((RemoteConnection) node(RemoteConnection.class, "conn:" + w[1]));
                case "send" -> {
                    DataReceivedCallback cb = receivers.get("conn:" + w[1]);
                    if (cb != null) cb.dataReceived(HexFormat.of().parseHex(w[2]));
                }
                case "tick" -> {
                    List<Runnable> run = new ArrayList<>(delayed);
                    delayed.clear();
                    run.forEach(Runnable::run);
                }
                case "playing" -> {
                    playing = Boolean.parseBoolean(w[1]);
                    playingObservers.forEach(o -> o.valueChanged(playing));
                }
                case "position" -> {
                    position = Double.parseDouble(w[1]);
                    positionObservers.forEach(o -> o.valueChanged(position));
                }
                case "ids" -> idObservers.get(Integer.parseInt(w[1])).valueChanged((Object) w[2].split(","));
                case "value" -> {
                    String[] p = w[2].split(" ");
                    valueObservers.get(Integer.parseInt(w[1])).directParameterNormalizedValueChanged(p[0], Double.parseDouble(p[1]));
                }
                default -> throw new IllegalArgumentException("bad scenario line: " + line);
            }
        }
        extension.exit();
    }
}
