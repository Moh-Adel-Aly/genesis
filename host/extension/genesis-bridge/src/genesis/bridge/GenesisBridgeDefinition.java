package genesis.bridge;

import java.util.UUID;

import com.bitwig.extension.api.PlatformType;
import com.bitwig.extension.controller.AutoDetectionMidiPortNamesList;
import com.bitwig.extension.controller.ControllerExtension;
import com.bitwig.extension.controller.ControllerExtensionDefinition;
import com.bitwig.extension.controller.api.ControllerHost;

/** GENESIS Bridge controller extension (production successor of the Spike B bank bridge). */
public final class GenesisBridgeDefinition extends ControllerExtensionDefinition {
    private static final UUID ID = UUID.fromString("a4f90dad-5297-5b1c-8a36-04d0ed5fa6c8");

    @Override public String getName() { return "GENESIS Bridge"; }
    @Override public String getAuthor() { return "GENESIS"; }
    @Override public String getVersion() { return "0.3.0"; }
    @Override public UUID getId() { return ID; }
    /** Same API level as the host-tested spike build. */
    @Override public int getRequiredAPIVersion() { return 18; }
    @Override public String getHardwareVendor() { return "GENESIS"; }
    @Override public String getHardwareModel() { return "Bridge"; }
    /** No MIDI ports: banks reach the device through its mailbox parameters (docs/bridge.md). */
    @Override public int getNumMidiInPorts() { return 0; }
    @Override public int getNumMidiOutPorts() { return 0; }

    @Override
    public void listAutoDetectionMidiPortNames(AutoDetectionMidiPortNamesList list, PlatformType platformType) {
        // Manual setup only.
    }

    @Override
    public ControllerExtension createInstance(ControllerHost host) {
        return new GenesisBridgeExtension(this, host);
    }
}
