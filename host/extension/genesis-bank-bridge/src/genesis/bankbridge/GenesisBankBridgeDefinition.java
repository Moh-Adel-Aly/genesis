package genesis.bankbridge;

import java.util.UUID;

import com.bitwig.extension.api.PlatformType;
import com.bitwig.extension.controller.AutoDetectionMidiPortNamesList;
import com.bitwig.extension.controller.ControllerExtension;
import com.bitwig.extension.controller.ControllerExtensionDefinition;
import com.bitwig.extension.controller.api.ControllerHost;

/** GENESIS Spike B bank bridge: official Bitwig controller extension (no Patchbay). */
public final class GenesisBankBridgeDefinition extends ControllerExtensionDefinition {
    private static final UUID ID = UUID.fromString("fed6ba37-218f-59fa-bc9f-db509aeee22b");

    @Override public String getName() { return "GENESIS Bank Bridge"; }
    @Override public String getAuthor() { return "GENESIS"; }
    @Override public String getVersion() { return "0.1.0"; }
    @Override public UUID getId() { return ID; }
    /** Device.createSpecificBitwigDevice / SpecificBitwigDevice.createParameter need API 12. */
    @Override public int getRequiredAPIVersion() { return 18; }
    @Override public String getHardwareVendor() { return "GENESIS"; }
    @Override public String getHardwareModel() { return "Bank Bridge"; }
    @Override public int getNumMidiInPorts() { return 1; }
    @Override public int getNumMidiOutPorts() { return 0; }

    @Override
    public void listAutoDetectionMidiPortNames(AutoDetectionMidiPortNamesList list, PlatformType platformType) {
        // Manual setup only: the coordinator picks the input port.
    }

    @Override
    public ControllerExtension createInstance(ControllerHost host) {
        return new GenesisBankBridgeExtension(this, host);
    }
}
