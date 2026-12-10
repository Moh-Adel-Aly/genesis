import java.io.DataInputStream;
import java.io.EOFException;
import java.io.FileInputStream;
import java.lang.reflect.InvocationHandler;
import java.lang.reflect.Method;
import java.lang.reflect.Proxy;
import java.util.ArrayList;
import java.util.List;

import com.bitwig.extension.ExtensionDefinition;
import com.bitwig.extension.callback.ConnectionEstablishedCallback;
import com.bitwig.extension.callback.DataReceivedCallback;
import com.bitwig.extension.controller.ControllerExtension;
import com.bitwig.extension.controller.ControllerExtensionDefinition;
import com.bitwig.extension.controller.api.ControllerHost;
import com.bitwig.extension.controller.api.RemoteConnection;

/**
 * OFFLINE check of the bank bridge (simulated host, NOT Bitwig). It drives
 * the real extension classes with a java.lang.reflect.Proxy stand-in for every
 * Controller API interface. It feeds the length-prefixed messages from a file
 * into the TCP receive callback and prints each sendRawMidiEvent call as
 * "status data0 data1". Only the extension's own decoding/injection logic is
 * exercised; Bitwig's behaviour is not.
 */
public final class BridgeOfflineCheck {
    static ConnectionEstablishedCallback connect;
    static DataReceivedCallback receive;
    static final List<String> raw = new ArrayList<>();
    static boolean disconnected;

    static Object stub(Class<?> type) {
        if (!type.isInterface()) {
            if (type == boolean.class) return false;
            if (type == int.class) return 58017;
            if (type == long.class) return 0L;
            if (type == double.class) return 0.0;
            if (type == float.class) return 0f;
            if (type == String.class) return "";
            return null;
        }
        InvocationHandler handler = (proxy, method, args) -> {
            switch (method.getName()) {
                case "setClientConnectCallback" -> connect = (ConnectionEstablishedCallback) args[0];
                case "setReceiveCallback" -> receive = (DataReceivedCallback) args[0];
                case "sendRawMidiEvent" -> raw.add(args[0] + " " + args[1] + " " + args[2]);
                case "disconnect" -> disconnected = true;
                case "hashCode" -> { return System.identityHashCode(proxy); }
                case "equals" -> { return proxy == args[0]; }
                case "toString" -> { return "stub " + type.getSimpleName(); }
                default -> { }
            }
            Class<?> result = method.getReturnType();
            return result == void.class ? null : stub(result == Object.class ? String.class : result);
        };
        return Proxy.newProxyInstance(BridgeOfflineCheck.class.getClassLoader(), new Class<?>[] {type}, handler);
    }

    public static void main(String[] args) throws Exception {
        ControllerExtensionDefinition definition = null;
        for (ExtensionDefinition d : java.util.ServiceLoader.load(ExtensionDefinition.class)) {
            definition = (ControllerExtensionDefinition) d;
        }
        ControllerHost host = (ControllerHost) stub(ControllerHost.class);
        ControllerExtension extension = definition.createInstance(host);
        extension.init();
        connect.connectionEstablished((RemoteConnection) stub(RemoteConnection.class));
        try (DataInputStream in = new DataInputStream(new FileInputStream(args[0]))) {
            while (true) {
                int size;
                try { size = in.readInt(); } catch (EOFException end) { break; }
                byte[] message = new byte[size];
                in.readFully(message);
                receive.dataReceived(message);
            }
        }
        for (String line : raw) System.out.println(line);
        System.err.println("raw events: " + raw.size() + ", disconnected: " + disconnected);
    }
}
