# OP25 Web Scanner

**Turn a small computer and a USB radio into a police, fire and EMS scanner you listen to from your phone.**

You type in the frequencies and talkgroups for your area, and it does the rest. Then you open a web page on any
phone or computer in the house and press **Start listening**.

![The web page](docs/page.png)

- Follows digital **P25** radio systems, Phase 1 and Phase 2
- Shows who is talking, and has Hold, Skip and Lockout buttons
- Groups your talkgroups under buttons, so you can hear only Fire, or only Police
- Keeps playing with your phone's screen off
- Holds several radio systems and switches between them from the page
- Finds the best gain for your antenna by itself
- Starts on its own after a power cut

It's built on [OP25](https://github.com/boatbod/op25), the free P25 decoder. This adds the setup and the web page.

**It can't play encrypted calls.** Nothing can. Many police departments encrypt, so check yours first
([Step 1](#step-1-look-up-your-frequencies-and-talkgroups)). Scanner laws differ from place to place, so check those too.

---

## What you need

| | |
|---|---|
| **A computer that stays on** | An old PC, or a Raspberry Pi 4 or 5. It needs one of these systems, 64-bit: Ubuntu 22.04 or 24.04, Debian 12 or 13, or Raspberry Pi OS. It will be erased if you install a new system on it |
| **A USB radio** | An **RTL-SDR** stick (RTL-SDR Blog V3 or V4 is a good choice), or an **SDRplay** (RSP1A, RSP1B, RSPdx, RSPduo) |
| **An antenna** | One made for your system's band. Most P25 systems are at 700 or 800 MHz |
| **About an hour** | Mostly waiting. A Raspberry Pi takes longer |

The steps go in order. Under each one is a **Trouble?** line: click it if something doesn't look right.

---

## Step 1: Look up your frequencies and talkgroups

1. Go to [radioreference.com](https://www.radioreference.com), open the **Database**, and pick your state and county.
2. Open the **trunked system** your police or fire department uses. Its type should say **Project 25** (P25).
3. Find **Sites and Frequencies**. Each row is a radio tower. Pick the one **nearest you**, and write down:
   - the **control channels**: the ones in **red** or **blue**, often marked with a `c`
   - the **talk frequencies**: all the others in that row
4. Further down are the **talkgroups**. Write down the number (**DEC**) and name of each one you want to hear. You
   can also select the rows with your mouse and copy them: the setup understands them as they are.

> **What are these?** A trunked system shares a few frequencies between everyone. The *control channel* announces each
> call and which frequency it's on. A *talkgroup* is like a channel: "Fire Dispatch" is one.

<details>
<summary><b>Trouble?</b></summary>

| Problem | Try this |
|---|---|
| My county lists only plain frequencies, no trunked system | If the **Mode** column says **P25**, setup can do one such channel at a time: answer **2** when it asks what kind it is. If it says FM or FMN, that's an ordinary analog channel, and this program doesn't play those |
| The type is DMR, NXDN, EDACS or Motorola Type II | This program is only for P25 |
| Which tower? | The nearest one is usually best, even if another covers your county. A row named "Simulcast" is several towers sending the same thing, and is fine |
| The mode is `DE` or `TE` | Always encrypted, so you can't hear it. `De` or `Te` means only sometimes. `D` or `T` is clear |
| The colors don't show | Look for a `c` after the frequency, or use all of them as control channels. It takes a little longer to find the right one |
| Your scanner has a talkgroup 65535 | That isn't a real talkgroup. Scanners use it to mean "everything". In setup, choose to play everything |

</details>

## Step 2: Get the computer ready

**Already running Ubuntu, Debian or Raspberry Pi OS?** Go to Step 3.

**On a Raspberry Pi:** use [Raspberry Pi Imager](https://www.raspberrypi.com/software/) on another computer to put
**Raspberry Pi OS (64-bit)** on the SD card. When it offers to edit the settings, set a username and password, your Wi-Fi, and
turn on **SSH**.

**On a PC:** put [Ubuntu 24.04](https://ubuntu.com/download/server) on a USB stick and start the PC from it. **This
erases the PC.** When it asks, tick **Install OpenSSH server**.

Then plug it into your router, or put it on your Wi-Fi.

<details>
<summary><b>Trouble?</b></summary>

| Problem | Try this |
|---|---|
| The PC starts Windows instead of the USB stick | Press the boot menu key as it turns on. It's often F12, F11, F10 or Esc |
| The Pi doesn't show up on the network | Give it 3 minutes the first time. Then check the Wi-Fi name and password in Imager, or use a network cable |
| Is mine 64-bit? | Run `dpkg --print-architecture`. It should say `amd64` or `arm64` |
| Which system do I have? | Run `cat /etc/os-release` |

</details>

## Step 3: Plug in the radio

1. Screw the antenna onto the radio.
2. Plug the radio straight into the computer, not through a hub.
3. Put the antenna by a window, or higher if you can, and away from the computer.

**Only if you have an SDRplay:** download the **Linux API** from [sdrplay.com/api](https://www.sdrplay.com/api/) and put the
file in your home folder or in Downloads. It has to come from them, because you accept their license.

<details>
<summary><b>Trouble?</b></summary>

| Problem | Try this |
|---|---|
| Is the computer seeing the radio? | Run `lsusb`. Look for **Realtek** or **RTL2838** (RTL-SDR), or **1df7** (SDRplay). If it isn't there, try another USB port |
| Which antenna? | For 700 or 800 MHz, a straight whip about **3.5 inches (9 cm)** long works. A longer one is not better |
| RSPduo with two antennas | You need one on each tuner to follow two systems. For one system, use tuner 1 |
| The SDRplay file is on another computer | Copy it over with `scp SDRplay_RSP_API-Linux*.run yourname@its-address:` |

</details>

## Step 4: Install

**1.** Open a terminal on the computer. From another computer, you can use `ssh yourname@its-address`.

**2.** Paste this line and press Enter. Don't put `sudo` in front:

```
bash <(curl -fsSL https://raw.githubusercontent.com/kg5hfl/op25-web-scanner/main/install.sh)
```

**3.** Type your password when it asks. Nothing shows while you type. Then pick your radio: **1** for RTL-SDR, **2** for SDRplay.

**4.** Wait. "Compiling" is the long one: around 10 minutes on a PC, up to an hour or more on a Raspberry Pi.

<details>
<summary><b>Trouble? If the installer stops</b></summary>

It says what went wrong, and you can always **run the same line again**. Finished steps are skipped.

| Problem | Try this |
|---|---|
| `curl: command not found` | `sudo apt update && sudo apt install -y curl` |
| "Run this as your normal user" | Leave out the `sudo` |
| "Your user can't use sudo" | Log in as the user you made when you installed the system |
| "This needs Ubuntu 22.04 or 24.04..." | Your system is a different version. Put one of the listed ones on it |
| "Updating the package list" fails | Check the internet connection: `ping -c 3 github.com`. Then run it again |
| It says the disk is short of space | It needs about 5 GB. `df -h ~` shows what's free |
| "Compiling" fails, with `Killed` in the lines above | It ran out of memory. Close other programs, or restart the computer, and run it again |
| "OP25 was built but won't load" | `rm ~/op25-scanner/config/op25-built`, then run the installer again to build it fresh |
| My connection dropped during the wait | Log in and run the line again. To avoid it next time: `sudo apt install -y tmux`, type `tmux`, then run the line. After a drop, `tmux attach` brings it back |
| It's waiting for the SDRplay file | See [Step 3](#step-3-plug-in-the-radio) |
| Something else | Everything it did is in `~/op25-scanner-install.log`. The reason is near the end |

</details>

## Step 5: Type in your frequencies and talkgroups

The installer goes straight into this. To come back to it later, run:

```
scanner setup
```

| It asks for | What to type |
|---|---|
| A short name | Anything, like `County Fire` |
| What kind is it? | **1** for a trunked system. That's nearly always it |
| Control channels | The red and blue ones, with spaces between: `770.10625 770.35625` |
| Talk frequencies | The others from that row. You can press Enter to skip this |
| Talkgroups | **1** to type or paste them, **2** to read a file, **3** to hear everything |
| What should play? | **1** for only your list, **2** for everything, with yours cutting in first |

**Typing talkgroups:** one on each line, the number and then a name. A name in `[brackets]` starts a group, and each group
gets a button on the page. Type `done` when you're finished:

```
[Fire]
1201 County Fire East
1202 County Fire West
[Sheriff]
1101 Sheriff Dispatch
done
```

**Pasting from RadioReference:** copy the talkgroup rows on their page and paste them. Then type `done`.

**From a file:** the CSV download that RadioReference gives its Premium members works as it is. So does one you make
yourself, like [this example](examples/talkgroups.csv).

<details>
<summary><b>Trouble?</b></summary>

| Problem | Try this |
|---|---|
| "No frequency found there" | Type them in MHz with the decimal point: `770.10625`, not `77010625` |
| "Outside the usual P25 bands" | Check for a typo. If it's right, answer `y` |
| "Skipped, no talkgroup number at the start" | Each line has to begin with the **DEC** number, not the hex one |
| It's stuck after I pasted | It's waiting for more. Press Enter, type `done`, and press Enter again |
| How do I paste? | In most terminals, right-click, or Ctrl+Shift+V. On a Mac, Cmd+V |
| "Can't read that file" | Use the whole path, like `/home/pi/Downloads/talkgroups.csv` |
| I made a mistake | Finish, then run `scanner setup` and choose **Change a system** |

</details>

## Step 6: Let it tune itself

When it asks to find the best settings, answer **y**. It tries different gain settings, for about 5 minutes, and keeps the best one. To do it again
after moving the antenna:

```
scanner tune
```

It counts how many messages a second it can read from the control channel:

| Messages a second | |
|---|---|
| 25 or more | Excellent |
| 15 to 25 | Good |
| 5 to 15 | Fair. You'll miss some calls |
| Under 5 | Weak. Calls will be choppy or missing |

If it hears nothing, it also tries the other type of control channel, and looks for the control channel on your talk
frequencies.

<details>
<summary><b>Trouble?</b></summary>

| Problem | Try this |
|---|---|
| "Couldn't hear the control channel at any setting" | Check the antenna first: is it screwed on, and near a window? Then check the frequencies in `scanner setup`. They must be for the tower nearest you |
| Still nothing | Try a different tower's control channels. The nearest one can be blocked by a hill or a building |
| It's weak or fair | Move the antenna: higher, by a window, outside if you can. This helps far more than any setting. Then run `scanner tune` again |
| Strong signal, but it's still poor | Too much gain is as bad as too little. Close to the tower, try `scanner gain 20` (RTL-SDR) or `scanner gain IFGR:50,RFGR:4` (SDRplay, where bigger numbers mean less gain) |
| RTL-SDR Blog V4 hears nothing | Make sure it isn't using an old driver: `rtl_test -t` should say **RTL-SDR Blog V4 Detected**. Run `scanner logs` if it says the device is busy, and stop the scanner first with `sudo systemctl stop scanner-op25` |
| A cheap stick with no name | Those can be far off frequency. `scanner tune` corrects for some of it, once it hears something. You can also try by hand: `scanner ppm 30`, then `scanner ppm -30`, and so on |

</details>

## Step 7: Listen

1. Setup ends by showing an address like `http://192.168.1.50:8000`. Open it on your phone, on the **same Wi-Fi**.
   (`scanner` shows the address again.)
2. Check that it says **Receiver online** at the top, with green signal bars.
3. Press **Start listening**, and wait for a call.
4. To make it an app: on Android, Chrome's menu, then **Add to Home screen**. On an iPhone, the Share button, then **Add to Home Screen**.

**The buttons**

- **Hold** stays on the talkgroup that's talking. Press it again to let go.
- **Skip** drops this call. **Lockout** silences that talkgroup until the scanner restarts.
- **Listen to** picks groups. **All** plays everything you set up.
- **All talkgroups**, On or Off: everything on the system, or only your list.
- **Radio systems** switches to another system you've set up. It takes about 30 seconds.
- **Mode: Screen off** keeps playing with the phone locked, a few seconds behind.

It's one radio, so Hold, Skip and switching change it for everyone who's listening.

<details>
<summary><b>Trouble?</b></summary>

| Problem | Try this |
|---|---|
| The page doesn't open | Be on the same network as the computer: not mobile data, and not a guest Wi-Fi. Type `http://`, not `https://`, and `:8000` at the end |
| It opened yesterday but not today | Your router may have given the computer a new address. Run `scanner` to see it. To keep it the same, look for "DHCP reservation" in your router's settings |
| "Waiting for OP25" | Give it a minute after a restart. If it stays, run `scanner check` |
| Calls show up, but there's no sound | Press **Stop listening**, then **Start listening**. Turn up the phone and the volume on the page |
| No sound on an iPhone | Turn off silent mode with the switch on the side. Or use **Screen off** mode |
| The sound stops when the screen locks | Use **Mode: Screen off** |
| Good signal, but it only says "Scanning…" | It may just be quiet. Set **All talkgroups** to On for a while: if calls play, the talkgroups in your list aren't in use, or are on another tower |
| Talkgroups show as numbers | They aren't in your list. Add them with `scanner setup` |
| Choppy or robotic voices | The signal is weak, or the gain is wrong. See [Step 6](#step-6-let-it-tune-itself) |

</details>

---

## If something's wrong

Start here. It checks everything and tells you what to do:

```
scanner check
```

| Problem | Try this |
|---|---|
| It worked, and then stopped | `scanner restart`, and wait a minute |
| The radio was unplugged | Plug it back in and wait a minute. It starts again by itself |
| An SDRplay stays dead after a restart or a switch | Unplug its USB for 5 seconds and plug it back in. If that doesn't do it: `sudo systemctl restart sdrplay`, then `scanner restart` |
| Two RTL-SDRs swapped places | Give each its own name. Run `scanner logs` to be sure they're both seen, then `sudo systemctl stop scanner-op25 'scanner-op25-site@*'`, plug in **one** and run `rtl_eeprom -s SCAN1`. Do the same for the other with `SCAN2`. Replug both, then `scanner apply` |
| I want to see the details | `scanner logs` |
| Asking for help | [Open an issue](https://github.com/kg5hfl/op25-web-scanner/issues) with what `scanner check` and `scanner logs` print. They show your frequencies and home network addresses, so take out anything you'd rather not share |

## Get help from an AI

If you use an AI such as Claude, ChatGPT or Gemini, it can walk you through this. Start a new chat and paste:

```
Help me with OP25 Web Scanner. Read this first, and follow it:
https://raw.githubusercontent.com/kg5hfl/op25-web-scanner/main/AGENTS.md

What I want to do:
```

Finish the last line in your own words, like "install it on an old PC" or "it says the signal is weak". It helps to paste what
`scanner check` prints.

- **If your AI can't open links:** open [AGENTS.md](AGENTS.md), copy it all, and paste it into the chat.
- **Good jobs for it:** turning a RadioReference table into a talkgroup file, or explaining an error.
- **Check its numbers.** An AI can make up frequencies and talkgroups. Use the ones from RadioReference.
- **Never give it your password.**

To change the code, open this project in an AI coding tool. Many of them read `AGENTS.md` by themselves.

## All the commands

| Command | What it does |
|---|---|
| `scanner` | Checks everything and shows the web address |
| `scanner setup` | Add, change or remove systems, frequencies and talkgroups |
| `scanner tune` | Finds the best gain |
| `scanner apply` | Uses a talkgroup file you edited |
| `scanner gain 36` | Sets the gain by hand |
| `scanner ppm -2` | Sets the frequency correction by hand |
| `scanner restart` | Restarts it |
| `scanner logs` | Shows what went wrong |
| `scanner update` | Gets the newest version. Your settings are kept |
| `scanner uninstall` | Removes it |

**Editing a long talkgroup list:** the files are in `~/op25-scanner/config/talkgroups/`, one for each system. Change one with
`nano`, or in a spreadsheet, then run `scanner apply`. In the `priority` column, 1 cuts in on 2, and so on up to 5.

**Two systems at once:** with an SDRplay RSPduo, or two RTL-SDR sticks, `scanner setup` offers to follow two systems at the
same time once you've added two.

## Away from home

The page has no password, so it only answers your home network and VPNs. **Don't open port 8000 on your router.** Use a
VPN to your home, such as WireGuard on your router, or [Tailscale](https://tailscale.com) on the scanner and on your phone.

## What it's been tested on

| | |
|---|---|
| RTL-SDR Blog V3 and V4 on Debian 13 | Installed, set up and tuned on real systems, with calls coming through on both radios at once |
| Ubuntu 22.04 and 24.04 | Installer and setup, on test machines without a radio |
| SDRplay RSPduo | The version this came from runs on one every day, on Ubuntu 22.04. This installer hasn't been tried with an SDRplay yet |
| Debian 12, Raspberry Pi OS, other SDRplay models | Should work, not tried yet. [Tell us how it went](https://github.com/kg5hfl/op25-web-scanner/issues) |

## For the curious

OP25's `rx.py` decodes the radio and sends the sound to `server.py`, which passes it to your browser. `setup.py` turns your
answers into OP25's files. Everything is in `~/op25-scanner`, and runs as three services: `scanner-op25`,
`scanner-op25-site@tuner2` (only with two receivers) and `scanner-web`.

The tests don't need a radio: `python3 -m unittest discover tests`

MIT License. OP25 is a separate program with its own license (GPL v3). The installer downloads it from its authors.
