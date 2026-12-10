package genesis.bridge;

import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;

/**
 * Reads the companion service's per-user token file ({@code %LOCALAPPDATA%\GENESIS\service.token},
 * JSON {@code {"schemaVersion":1,"token":"...","port":...}}, written by
 * service/genesis_service/config.py). Read on every hello: the service creates a fresh token at
 * every start and deletes the file on exit, so a stopped service means no session can authenticate.
 * The token is never logged.
 */
final class TokenFile {
    static final long MAX_BYTES = 4096;
    /** Offline tests only: overrides the path (system property, never set in Bitwig). */
    static final String OVERRIDE_PROPERTY = "genesis.bridge.tokenFile";

    private TokenFile() {
    }

    static Path path() {
        String override = System.getProperty(OVERRIDE_PROPERTY);
        if (override != null && !override.isEmpty()) {
            return Path.of(override);
        }
        String base = System.getenv("LOCALAPPDATA");
        if (base == null || base.isEmpty()) {
            base = Path.of(System.getProperty("user.home"), "AppData", "Local").toString();
        }
        return Path.of(base, "GENESIS", "service.token");
    }

    static String read() {
        try {
            Path p = path();
            if (!Files.isRegularFile(p) || Files.size(p) > MAX_BYTES) {
                return null;
            }
            return BridgeProtocol.tokenFromJson(Files.readString(p, StandardCharsets.UTF_8));
        } catch (Exception e) {
            return null;
        }
    }
}
