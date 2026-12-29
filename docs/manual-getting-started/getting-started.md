# SORA Radio Echo Sounder: Getting Started

Manual revision: 1  
Last updated: 2026-12-29

This manual covers initial setup, including both how to test the radar before deployment (in a loopback test) and general guidelines for field deployment.

## Basic guidance to prevent damage

1. **Never power up without a suitable attenuator or antenna connected to the TX port.** When the radar is not in use, keep the 50 ohm terminator on the TX port. Before powering up, remove it and connect either an antenna or a suitable attenuator leading to a loopback cable. The terminator is there to cover the port when it is idle; do not transmit into it.
2. **Use at least 40 dB of attenuation between TX and RX when doing loopback tests.** The transmitter (in some configurations) can put out up to 100 W of RF power. The RX port is safe to about 1 W of input. A loopback should always go through 40 dB or more of attenuators, with the first attenuator matching or exceeding the maximum transmit power.
3. **Do not use the two red-capped ports** marked NO CONNECTION.
4. **Avoid bending cold coax cables** and never bend them sharply. Coax cables are easy to break in the cold. Keep them in a tent or on your body for an hour or so prior to installing them. Avoid tight bends or continuous flexing as much as possible.

## Your unit

Units differ in a few values. The ones for your unit are on the unit's own pages in the repository (`docs/units/<hostname>/`), which is also on the radar itself at `~/englacial-radar-runner`.

| What | Where to find it | Example (unit SORA-E-002) |
|---|---|---|
| Hostname | Unit notes; follows the number on the label inside the lid | `englacial-radar-2` |
| User name and passwords | Sent to you separately | user `englacial` |
| `tx_gain` as shipped | `docs/units/<hostname>/radar.yaml` | 30 |
| Highest allowed `tx_gain` | `manager.limits.max_tx_gain` in `docs/units/<hostname>/local.yaml` | 70 (about 8 W) |
| Loopback reference | `docs/transit-reference/README.md` | `20261217-radar2-field-loopback-tx30.json` |

Where this manual says `<hostname>`, use your unit's hostname.

## 1. Unboxing and checking for damage

> Video: You can also refer to a video version of the unboxing and loopback check setup if you prefer: <https://www.youtube.com/watch?v=cG73rfMBMAU>

Inspect the outside of the radar Pelican case for any obvious damage before opening it. Then open the box.

1. A piece of dark gray and red foam lies on top of the electronics. Lift it straight out. (Save it for return packaging if you can!)
2. Compare the inside with the two photos below.
3. Look for:
    - cracks in the teal box holding the Raspberry Pi and SDR
    - bent bolts or standoffs under the power amplifier (the block with two fans)
    - any cable that has come unplugged: On the Raspberry Pi there should be two USB cables on the left, one cable in the middle, and the Ethernet cable on the right
    - anything loose in the case.
4. If you can, send a photo or two of the inside for us to double check.

![As-shipped configuration with the foam insert in place](figures/case-foam-insert.jpg)

![Inside the case: base](figures/case-inside-base.jpg)
![Inside the case: lid](figures/case-inside-lid.jpg)

Most likely you will find nothing. **If anything looks damaged, get in touch before applying power.**

Besides the radar you will need these parts from your kit for the rest of this manual:

| Part | Used for |
|---|---|
| Power cable: M12 (round, screw-on) to Anderson Powerpole | Power |
| 12 V supply: wall adapter with Powerpole, or a 12 V battery lead | Power |
| Ethernet cable: M12 (round, screw-on) to RJ45, and a USB Ethernet adapter | Laptop or router |
| Loopback kit: short SMA cable, large high-power attenuator, small attenuator, SMA female-to-female adapter, 30 ft (9 m) SMA cable | Loopback test |
| SMA torque wrench | Every SMA connection in the field |
| Antenna cables | Field setup |

## 2. Basics of the instrument

All connections are on two panels located on the back of the case:

![Power panel: switch, 12 V power, Ethernet](figures/panel-power.jpg)
![Radar panel: lights, START/STOP button, RX and TX ports](figures/panel-rf.jpg)

### Power

- The radar runs from **10 to 16 V DC**: a 12 V battery, a vehicle's 12 V system, or the wall adapter in the kit (110 to 220 V AC) are all suitable power options.
- It draws less than 50 W continuously. Ideally, choose a supply and wiring rated for about **100 W** (8 to 10 A at 12 V) to give some margin.
- The power cable has a round M12 connector for the radar and an Anderson Powerpole connector for the supply. The M12 connector is keyed and only goes in one way: line up the key, push, then turn the ring until it stops. The power and Ethernet connectors have different keys and cannot be swapped.
- The red switch is only an on/off switch. It carries a battery symbol, but **there is no battery in the radar.**
- Inside is a small backup capacitor that keeps the computer alive for some seconds after power is lost, so that it shuts down cleanly. That is why you may simply switch the radar off or cut its supply (section 4).

### RF ports

- The **bottom two** SMA ports are the ones you use: **RX** (left) and **TX** (right).
- The **top two** ports, under red caps and marked NO CONNECTION, are connected to nothing inside. Leave the caps on.
- With two identical antennas it does not matter which antenna is on TX and which on RX. The ports themselves are not alike: TX delivers up to about 100 W, and RX is a sensitive input that is **safe to 1 W at most** and should see far less in most configurations.
- **Torque every SMA connection** with the torque wrench from the kit: turn until the wrench clicks over, then stop. Finger tight is fine for bench tests.
- **Coax cables:** keep bends gentle and protect cables from repeated flexing. Cold cables crack inside when they are bent. Before you route cables to the antennas, warm them (an hour in a tent or vehicle), then install them. Once in place they tolerate the cold.

### Connecting a laptop

The radar runs by itself: the button and the lights are enough to start, stop and see its state. A laptop is needed to check results and to change settings.

**Ethernet to laptop:** Screw the M12 end of the Ethernet cable onto the ETHERNET port and plug the other end into your laptop (through the USB adapter if it has no Ethernet port). The cables in the kit are long enough to reach into a tent or vehicle. Then, in a terminal:

```
ssh englacial@<hostname>.local
```

The first connection after the cable is plugged in can take a minute. On the radar, the most useful commands are:

```
radarctl status          # state, last run, each safety check ("gate")
radarctl start           # the same as pressing the button to start
radarctl stop            # the same as pressing the button to stop
```

For anything longer than a quick look, work inside `tmux` so that a dropped connection does not end what you were doing.

**Status page.** In a browser on the same laptop:

```
http://<hostname>.local:8080
```

This page shows the radar's state, warnings, recent collections and plots of the sensor readings. It is read-only on purpose: you cannot start or stop the radar from it. It has no password, so anyone on the same network can see it.

### Getting online

The radar does not need the internet to work, however an Internet connection enables us to support remotely and data can be transferred to cloud storage.

**Ethernet to a router** (for example a Starlink router): plug the RJ45 end into the router instead of the laptop. Nothing has to be set on the radar. A laptop on the same local network can use SSH and the status page as described above.

**Wi-Fi:** Keep the access point within a few metres. This is not recommended for field deployments while in motion. The radar's network settings are netplan files in `/etc/netplan/`. To join a network, log in over Ethernet first, then:

> **Editing files on the radar.** Several steps in this manual edit a settings file. Two text editors are installed, `nano` and `vim`. Wherever a step shows both commands, run one of them, not both.
>
> - `nano` is the simpler one: type to edit, press Ctrl+O then Enter to save, and Ctrl+X to exit.
> - `vim`: press `i` to start typing and Esc when done, then type `:wq` and Enter to save and exit (`:q!` and Enter exits without saving).

1. Create a settings file for your network:

    ```
    sudo nano /etc/netplan/60-field-wifi.yaml
    # or
    sudo vim /etc/netplan/60-field-wifi.yaml
    ```

    with this content (the indentation and the quotes matter):

    ```
    network:
      version: 2
      wifis:
        wlan0:
          dhcp4: true
          access-points:
            "NETWORK NAME":
              password: "PASSWORD"
    ```

2. Make the file readable by root only (it holds the password), check it, then apply it. The check (`netplan generate`) changes nothing: it prints nothing if the file is valid and names the line if it is not. Fix any error before running the last command:

    ```
    sudo chmod 600 /etc/netplan/60-field-wifi.yaml
    sudo netplan generate
    sudo netplan apply
    ```

3. Check that it worked. The first command should show `wlan0` as `routable`, and the second should print an address (allow up to a minute):

    ```
    networkctl status wlan0
    ip -4 addr show wlan0
    ```

The radar remembers the network and rejoins it after every power-up. To add another network, add a second entry under `access-points:` in the same file and run `sudo netplan apply` again. To forget a network, delete its entry (or the whole file) and run `sudo netplan apply`.

To list the networks the radar can see:

```
sudo wpa_cli -i wlan0 scan
sudo wpa_cli -i wlan0 scan_results
```

## 3. Running a loopback test

> Video: <https://www.youtube.com/watch?v=cG73rfMBMAU>

In a loopback test the transmitter is connected to the receiver through attenuators and a long cable instead of antennas. The radar should then record one clean, strong echo at a known delay. Do it when the radar arrives to check for any internal problems and make sure you know how the radar software works. You can repeat this test whenever you want to know whether a problem is in the radar or in the antennas and cables.

### What you need

- The radar, power cable and a 12 V supply
- Ethernet cable and a laptop
- Short SMA cable
- High-power attenuator (the large one with black cooling fins)
- Small attenuator
- SMA female-to-female adapter
- 30 ft (9 m) SMA cable, which serves as a delay line
- A place outdoors with a clear view of the sky, so that the GPS is tested too. A large window may do

Use the attenuators that came with your unit, at the `tx_gain` your unit shipped with. The loopback kits differ between units; `docs/transit-reference/README.md` lists each unit's kit and settings.

### Connections

Connect in this order, starting at the radar's TX port:

| Step | Part | Notes |
|---|---|---|
| 1 | **TX** port | Bottom right |
| 2 | Short SMA cable |  |
| 3 | **High-power attenuator** | Must be the first attenuator after TX. Either end may face TX |
| 4 | Small attenuator | Screws onto the high-power one |
| 5 | Female-to-female adapter |  |
| 6 | 30 ft SMA cable |  |
| 7 | **RX** port | Bottom left |

![The attenuator chain: short cable from TX (right), high-power attenuator, small attenuator, adapter, long cable to RX](figures/loopback-attenuators.jpg)
![Everything connected: power, Ethernet, and the loopback between TX and RX](figures/loopback-connected.jpg)

Then connect power (do not switch on yet) and Ethernet. For this test, finger-tight SMA connections are enough.

> **The order matters.** The small attenuator cannot take the transmitter's power by itself, and the receiver cannot take it at all. If the high-power attenuator is missing or not first in line, do not switch on.

> **Check the lower gain key first.** Before running a loopback test, open the case and confirm that the lower gain key (the small plug with a blue tag, shown in the photo in section 5.3) is installed in the amplifier control board. Without it the amplifier can deliver up to 100 W, far more than the loopback settings assume.

### Running the test

1. Switch on and wait for the steady yellow READY light (about two minutes).

2. Optional but recommended on the first test: log in and confirm that `tx_gain` is still the shipped value before transmitting.

    ```
    grep tx_gain /etc/radar-runner/radar.yaml
    ```

    The first of the two lines printed (the one under `RF0`) is the one that counts.

3. Press START/STOP. Yellow fades in and out, then green comes on.

4. Let it record for **two minutes**.

5. Press START/STOP again and wait for steady yellow.

### Checking the results

**From the lights.** The green light came on, stayed on, and the yellow light never blinked fast: the radar transmitted, received and passed its own checks.

**From the laptop.**  `radarctl status` should show `state: ready`, the last run stopped by the button, and every gate `ok`. On the status page, look for a GPS fix and for warnings. Two warnings are normal at this stage:

- a **turn-on check** warning that the check "is not at low power". Before every start the radar makes a short check run at a `tx_gain` of at most 40 (section 5.4). At the shipped `tx_gain` the recording itself is no higher than that, and the warning says so. It appears on every start while `tx_gain` is 40 or below and stops once `tx_gain` is raised above 40;
- a **low capacitor voltage** shortly after power-up: the backup capacitor is still charging.

**Against the reference.** Each unit ships with the numbers from a loopback test made before it left. To compare your run with them, on the radar:

```
cd ~/englacial-radar-runner
mamba activate orca
python tools/transit_check/transit_check.py \
    "$(ls -dt /mnt/nvme/radar-runner/collections/*/ | head -1)" \
    docs/transit-reference/<reference file for your unit>
```

This compares the newest collection with the reference. A healthy radar gives:

| Number | Expect |
|---|---|
| Peak sample | The same as the reference |
| Peak level | Within a few tenths of a dB of the reference |
| Pulses lost | A few percent (about 2 to 4 %) |

Run the comparison after the radar has stopped, not while it records. If the level is off by more than about 1 dB or the peak has moved, check each loopback connection and repeat before concluding anything, then send us the output.

**If it did not work:**

| What you see | Likely cause |
|---|---|
| No red POWER light | No 12 V at the connector, or the M12 connector is not screwed fully home |
| No yellow light after five minutes | The computer did not start. Switch off for 30 seconds and try again; then contact us |
| Yellow blinks fast | A check is failing. `radarctl status` names the check that is not `ok`; send us its output if the cause is not clear |
| `ssh` cannot find the radar | Wait a minute after plugging in; check both ends of the Ethernet cable; try another USB adapter |
| No GPS fix | Not enough sky. The radar runs without a fix, but the data then has no positions |

## 4. Powering on, lights and powering off

**Before switching on, something must be connected to TX:** the loopback (section 3) or an antenna (section 5).

**Power on.** Turn the red switch to ON. The red POWER light comes on at once. The computer takes about two minutes to start; then the yellow READY light is on steadily.

**The lights:**

| READY (yellow) | RUNNING (green) | Meaning | What the button does |
|---|---|---|---|
| Solid on | Off | Ready and waiting | Starts recording |
| Slowly fading in and out | Off | Starting up, or saving data after a stop. Do not interrupt | While starting: cancels the start. While stopping: nothing |
| Off | On | Recording data | Stops recording |
| Fast blinking | Off | Not ready: an automatic check is not passing, or the radar hit a fault | See below |
| Off | Off | Still starting up (first two minutes), or shutting down after power was removed | Nothing |

**Start and stop.** Press START/STOP once. The yellow light fades in and out while the radar prepares (about 35 seconds for the first start after power-up, about 20 seconds after that), then the green light comes on: the radar is recording. Press again to stop; yellow fades for a few seconds while the data is saved, then is steady again.

**Fast blinking yellow** means the radar will not run as it is. Nothing on the panel fixes this: log in, run `radarctl status`, and read which check is not `ok`, or ask us.

**Power off.**

1. If the green light is on, press START/STOP and wait for steady yellow.
2. Turn the red switch to OFF. The POWER light goes out at once. The computer runs on for about 15 seconds on the backup capacitor while it shuts down; you do not need to wait for it.

> **Let the capacitor charge first.** A clean shutdown needs a charged capacitor. After the radar has been off for a long time, leave it on for **at least 15 minutes** before switching off again; if it was running recently, 5 minutes is enough.

Losing power unexpectedly is handled the same way and does no harm: a collection in progress is closed and its data kept.

**Before working inside the case:** switch off, then discharge the backup capacitor. Hold the discharge button inside the case until the red light behind it goes out, or leave the radar switched off for 20 minutes. This matters only when you touch the electronics inside the teal box. The capacitor should also be discharged for shipping.

## 5. Initial field setup

For a kit with its own setup manual, follow that manual for the physical build and use this section for the first transmissions. Everything in this section assumes the loopback test has passed.

### 5.1 Suitable antennas

The radar transmits a chirp from **285 to 315 MHz** (center 300 MHz) and needs **two antennas**: one to transmit and one to receive.

| Requirement | Value |
|---|---|
| Frequency range | 285 to 315 MHz, well matched across the whole band (50 ohm) (Other frequency bands supported with a configuration change.) |
| Power rating | At least 10 W peak or 100 W peak, depending on the configuration  |
| Coupling between the two as installed (S12) | **-20 dB or less** is the minimum requirement; **-30 to -40 dB is better** |
| Pattern | Main lobe pointing down into the ice |

The coupling requirement protects the receiver: with the lower gain key installed (typically up to about 10 W, +40 dBm), -20 dB between the antennas leaves about 100 mW at the RX port, under its 1 W limit. Without the key the output can reach 100 W (+50 dBm), and -20 dB then puts the full 1 W on the RX port, with no margin. More isolation also gives the receiver more room for weak echoes from depth.

If you have a network analyser, measure S11 of each antenna and S12 between the two as they sit on the sled, on snow. If you do not, the stepped procedure in section 5.3 finds the same thing out safely.

The radar's ports are SMA. Most antennas of this size have N connectors, so plan for SMA-to-N cables. Keep the two antenna cables the same length and as short as the layout allows.

### 5.2 Antenna placement and orientation

`docs/manual-setup-arctic-trucks` is a worked example of all of this for one sled.

![Example: MVP300 antennas on a sled, side view](../manual-setup-arctic-trucks/figures/antenna-orientation.png)

- **Point both antennas into the ice.** For an antenna with a back reflector, the reflector is on top.
- **Orient both antennas the same way,** so that their polarisations match. Two antennas turned 90 degrees to each other lose most of the signal.
- **Separate them as far as is practical,** typically at the two ends of the sled with the radar between them. More separation means less coupling.
- **Keep conductors away from the antennas:** metal buckles and ratchets, fuel cans, wet or snow-filled covers. Secure the antennas with non-metallic straps.
- **Keep snow out of open-frame antennas.** A plastic tarp over the sled works.
- **Place the radar** where its two panels can be reached, with the case closed and latched. The GPS antenna is in the lid: do not put metal on top of the case.
- **Route cables** without sharp bends, with strain relief near each connector, and so that they do not flex with every movement of the sled. Warm the coax before installing it, and torque the SMA connections.
- Connect the antenna cables to **TX** and **RX**, and leave the red caps on the other two ports.

### 5.3 First transmissions: start low, then step up

The active radar configuration is controlled by `/etc/radar-runner/radar.yaml`. The transmit and receive gain are both under `RF0`:

- `tx_gain` sets the transmit power, 1 dB per step.
- `rx_gain` sets the receiver gain, 1 dB per step.

> For details on every setting in this config file, refer to the ORCA docs: <https://orca.hisnr.com/docs/radar/sdr-interface/config/>

Approximate peak power at the TX port **with the lower gain key installed** (the exact figures for your unit are in its unit notes):

| `tx_gain` | Power |  |
|---|---|---|
| 30 | about -1 dBm | 1 mW |
| 40 | about +9 dBm | 8 mW |
| 50 | about +19 dBm | 80 mW |
| 60 | about +29 dBm | 0.8 W |
| 70 | about +39 dBm | 8 W: the maximum, set by `max_tx_gain` |

The radar refuses to start with `tx_gain` above its cap. Do not raise the cap.

**To change a setting:** stop the radar, then

```
sudo nano /etc/radar-runner/radar.yaml
# or
sudo vim /etc/radar-runner/radar.yaml
```

change the value under `RF0`, and save. The new value is used at the next start.

**The procedure:**

1. With the antennas connected, leave `tx_gain` at the shipped value. Start the radar, record for one minute, and stop.

2. Look at what was received:

    ```
    cd ~/englacial-radar-runner
    mamba activate orca
    python tools/turn_on_check/measure.py \
        "$(ls -dt /mnt/nvme/radar-runner/collections/*/ | head -1)"
    ```

    Two lines of its output matter now:

    - `raw maximum ... of full scale`: how much of the receiver's range the strongest signal fills. That signal is the **direct arrival**, straight from one antenna to the other.
    - the list of **peaks**: the direct arrival should be the strong peak a few samples after the radar's own internal leakage (near sample 75 to 78). One sample is about 5 m of path in air or about 3.5 m of coax, so with short cables the two merge into one peak.

3. **Is there a direct arrival at all?** If the peak is no stronger than the leakage was in the loopback notes for your unit, or the numbers jump from run to run, suspect a cable or connector before anything else. Do not raise the power to "find" a missing signal.

4. **Is the receiver overloaded?** If the raw maximum is at or near 1.0, the direct arrival is clipping. **Lower** **`tx_gain`** **first,** in steps of 5 to 10, until the raw maximum is at about 0.5 or less. At this point you know your antenna coupling: tell us the `tx_gain`, `rx_gain` and raw maximum, and we can work out S12 from them.

5. **Step up.** Raise `tx_gain` by **no more than 10 at a time**. After each step record a minute, run step 2 again, and check:

    - the peak is at the same sample as before, and its level rose by about as much as you raised `tx_gain`;
    - the raw maximum (see below);
    - on the status page, the amplifier temperature is steady and well under 50 C, and there are no new warnings.

    If you lowered `rx_gain` in the same step, expect the level to rise by that much less: `tx_gain` +10 together with `rx_gain` -10 leaves the level and the raw maximum about where they were. If the level does not follow the step, or anything else changes, go back one step and get in touch.

6. Stop at the cap (`tx_gain` 70) or earlier if we have agreed a lower working power for your setup.

**When the raw maximum gets close to 1.0 on the way up,** lower `rx_gain` by the amount you are about to add to `tx_gain` (for example `tx_gain` 40 to 50 together with `rx_gain` 40 to 30). This keeps the direct arrival inside the receiver's range. With closely coupled antennas the direct arrival may still clip at full power; that does not harm the radar as long as the coupling requirement in section 5.1 is met, but it affects the first part of each record. What balance of transmit power and receiver gain is right for your ice and antennas is worth a conversation with us once you have the first numbers.

> **The lower gain key inside the case.** A small plug-in resistor divider on the amplifier's control board (blue tag in the photo) holds the amplifier at a reduced gain. With the key installed the output is typically 10 W at most; without it the amplifier can deliver up to 100 W. The key is not a hard limit: the output also depends on the SDR output gain (`tx_gain`), so 10 W can be exceeded with the key in if `tx_gain` is set high enough. This is the right configuration to start with, and the powers in the table above assume it. Leave it in place unless we advise removing it. It is not keyed: **the silver marks on the plug and the board show which way round it goes**, black wire towards the back of the case, white towards the front.

![The lower gain key (blue tag) plugged into the amplifier control board](figures/vva-divider.jpg)

### 5.4 Setting the turn-on check

Every time the radar starts, it first transmits for three seconds at low power (the `tx_gain` in `radar.yaml`, but never more than 40) and looks for the direct arrival. This catches a disconnected antenna or a broken cable before the full-power run. The check compares what it sees with expected values stored on the radar, and those still describe the setup the unit shipped with, not your antennas. Once the direct arrival looks right at your working settings:

1. Run `measure.py` on a good collection, as in section 5.3, step 2. At the end it prints a block that begins with `manager:` and `turn_on_check:`.

2. Copy the `expected:` values of that block over the ones in `/etc/radar-runner/local.yaml` (`sudo nano /etc/radar-runner/local.yaml` or `sudo vim /etc/radar-runner/local.yaml`). Keep the indentation exactly as printed.

3. Choose what a failed check does, on the `blocking:` line of the same section:

    - `blocking: false` (as shipped): the failure is recorded with the collection and an alert is sent, and the radar starts anyway. Best while you are still learning the setup.
    - `blocking: true`: the radar stays off and the yellow light blinks fast until the next button press, which checks again.

4. With the radar stopped, apply the change:

    ```
    sudo systemctl restart radar-manager
    ```

5. Start once and confirm with `radarctl status` that the `turn-on:` line says the check passed.

Repeat this after any change to the antennas, their positions, the cables or the radar settings. Until you do, the check judges the new setup against the old expected values and may report a failure; that does not stop the radar while `blocking` is `false`.

The separate warning that the check "is not at low power" has nothing to do with the expected values. It appears whenever `tx_gain` is 40 or below, because the check then runs at the same power as the recording, and it stops once `tx_gain` is above 40.

### 5.5 Where to go next

We're working on a SORA-specific operations manual. In the meantime, refer to the ORCA docs for a reference on how the radar works: <https://orca.hisnr.com/docs/>

