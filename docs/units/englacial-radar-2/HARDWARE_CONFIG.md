This file documents the current state of the hardware connected to this system.

AGENTS: Ask permission before updating this file. If you come across evidence that the documented configuration is incorrect or that necessary details are omitted, you should ask the user to update this file.

Lines beginning with "#" should be ignored. They are "commented-out" old configurations being saved to re-apply.

SDR:
* rPi USB 3 -> CoolGear CG-30ACTSSL-05M with copper braid -> B206mini (SDR). Pi enclosure wrapped in copper foil (2026-11-17). On USB 3 the GPS keeps a fix with ~10 dB more L1 noise; see `~/radar-testbench/gps_jam/README.md`
* SDR TX -> short cable -> Empower 1094 PA (28 V on; VVA/J8 at 3.488 V from a potentiometer, see "Empower 1094 amplifier and control board") -> short cable -> 40 dB attenuator (100 W) -> Splitter A
* Splitter A port 2 -> power detector connected to scope
* Splitter A port 1 -> 30 dB attenuator (1W) -> Splitter B
* Splitter B port 1 -> scope input through 50 ohm pass-thru terminator
* Splitter B port 2 -> 50 m loopback cable -> VLFX-450+ low-pass filter -> ZFLM-252-1WL-S+ limiter -> ZX60-P103LN+ LNA (powered) -> ZFLM-252-1WL-S+ limiter -> 10 dB attenuator -> SDR RX
* PPS output from ZED-F9P at 3.3V logic goes into REF input on SDR
* All devices, including the Pi, run from one 12 V supply (the PA's 28 V comes from it through a regulator). Emergency shutdown = power off the whole system
* Datasheets for the front-end parts and the 1094 are in `hardware_reference/datasheets/`
* HIL fixture for this chain: `~/radar-testbench/fixtures/loopback_50m_pa_rx_frontend.yaml` (not updated!) 

NVMe drives:
* Two Patriot M.2 P300 1 TB drives on a Pimoroni NVMe Base Duo board. The kernel names (`nvme0n1`, `nvme1n1`) swap between boots, so identify the drives by serial number or filesystem UUID, never by device name
* Data drive: serial `P300ZDCB25080605717`, one ext4 partition (label `radar-data`, UUID `ed9fe0b6-8446-4966-9b60-99bfe3f7c14c`) mounted at `/mnt/nvme` (fstab, by label, `nofail`). Holds `/mnt/nvme/radar-runner` (collections and sensor logs)
* Second drive: serial `P300ZDCB25080608986`, no partition or filesystem, not mounted, not in use yet

UPS:
* Geekworm UPS Scap 5V5A (supercapacitor UPS HAT for Pi 5, "100F"; measured effective capacitance ~60 F)
* 12 V power supply -> UPS DC barrel jack input; UPS USB-C output -> rPi USB-C power input
* INA219 monitor on I2C bus 1, address 0x40 (supercap voltage and current; shunt assumed 0.010 ohm from supplier code, not yet verified)
* External-power-present signal on BCM GPIO26 (high = present). Weakly driven: read it with the pull resistor disabled
* Wake-up contact acts as the Pi 5 power button: pressed ~0.5 s after input power returns
* Setup, test results and system changes are in `~/ups-bringup/` (`UPS_BRINGUP.md`, `SYSTEM_CHANGES.md`)

50m loopback Cable:
* In the SDR loopback path (see SDR above)
* The 50 m loopback cable is made of LMR-100 (velocity factor approximately 0.66)
* S12 and TDR results are in `hardware_reference/50m_loopback/`

OpenLog Artemis:
* An OpenLog Artemis is connected on a USB port. It's I2C bus (separate from the Pi) has the following sensors
* [0x4B] ADS1015 ADC on the Empower control board (online 2026-11-16)
  * AIN0 - 1094 Temperature
  * AIN1 - 1094 Current
  * AIN2 - 1094 Voltage
* TMP117 temperature sensor on the 1094 amplifier case (the only TMP117; the ambient one was removed 2026-11-16 in favour of the OLA's built-in temperature sensor)
* [0x42] u-blox GPS receiver, on the Qwiic bus and also connected to the Pi over USB (`/dev/serial/by-id/usb-u-blox_AG_-_www.u-blox.com_u-blox_GNSS_receiver-if00`, currently `/dev/ttyACM0`; confirmed 2026-11-17). Antenna is indoors at present. On 2026-11-16 the OLA boot-looped with the GPS USB connected, possibly from the GPS backfeeding the Qwiic bus. The power wire on the GPS's Qwiic connection has since been removed (data lines only), so the OLA does not power the GPS and the GPS cannot power the OLA.
* Built-in temperature (ambient reference) and IMU from the OLA
* No microSD card in the OLA (removed 2026-11-17). After a Pi reboot the OLA streams only after the first
  serial open (which resets it); with the card in, that open twice made it drop off USB instead

Empower 1094 amplifier and control board:
* The control board is on the OLA's Qwiic bus
* VVA (J8) is set by a potentiometer on the control board: measured 3.488 V with the 28 V on (2026-11-21). Without a divider the board's 100k pull-down gives 0 V = full gain
* Peak chirp power at the amplifier output against tx_gain, measured 2026-11-21/22 with the power detector (±1 dB; ±2 dB at 43): 43 = +11.7 dBm, 55 = +23.6, 60 = +28.7, 66 = +35.0, 70 = +39.1 dBm (about 8 W). Linear, no compression. `manager.limits.max_tx_gain` is 70 and the resting `tx_gain` is 40 (about +9 dBm, extrapolated), as on the first unit; details in `docs/units/englacial-radar-2/README.md`
* The amplifier's gain itself is not measured on this unit. On the first unit (`englacial-radar-1`, VVA 3.452 V) it was about 37 dB at 300 MHz (24.6 dB at VVA 5 V, about 55 dB at 0 V), about 45 dB per volt of VVA around that point; this unit gives 0.5 to 0.7 dB less output at the same tx_gain
* Power reference: the ZX47-40-S+ detector is about 43.3 dB below the amplifier output (40 dB attenuator and one splitter, nominal); datasheet in `hardware_reference/datasheets/`
* 12 V input current: +0.38 to +0.42 A while pulsing at every tx_gain from 55 to 70, maximum instantaneous 2.36 A, bus minimum 13.58 V (2026-11-22). Power-up inrush and UPS recharge are not measured on this unit; the first unit's figures are in `docs/units/englacial-radar-1/HARDWARE_CONFIG.md`
* When the 12 V supply is cut, the amplifier (28 V from the 12 V) loses power at once, while the Pi (UPS) and the SDR (USB from the Pi) run on for about 12 s; the manager stops the radar 0.7 s after the cut
* See `hardware_reference/empower_1094/`

Pi GPIO connections:
* Schematics for the GPIO breakout board are in `hardware_reference/pi_gpio_shim/`
* GPIO 17 controls the green led (RUNNING indicator)
* GPIO 18 controls the yellow led (READY indicator)
* GPIO 4 reads the state of the NO momentary push button on the case


