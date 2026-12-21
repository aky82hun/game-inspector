# Game Inspector

[![CI](https://github.com/aky82hun/game-inspector/actions/workflows/ci.yml/badge.svg)](https://github.com/aky82hun/game-inspector/actions/workflows/ci.yml)

Linuxos (PySide6) program, amely megmutatja, milyen DLL-eket és felskálázókat (FSR, DLSS, XeSS)
használ egy Protonnal vagy Wine-nal futó játék.

![Futó játék összegzése: OptiScaler aktív, FSR 4.1.2 elérhető](docs/futo-jatek.png)

## Mit tud?

- **Futó játékok:** betöltött DLL-ek verzióval és forrással, grafikai API, motor, Proton-verzió,
  környezeti változók. Felismeri az FSR 4 upgrade-et, az OptiScalert és a vele érkező FSR-verziót,
  a játékba fordított FSR 2/3-at, valamint az anti-cheatet.
- **Teljesítmény:** GPU- és CPU-terhelés, VRAM, hőmérséklet, fogyasztás és memória grafikonon,
  CSV-mentéssel.
- **Telepített játékok:** a Steam és a Heroic játékainak felskálázói (DLL-ek és játékba fordított
  FSR 2/3), a beállított Proton, az FSR 4-es cserélhetőség, az OptiScaler-alkalmasság és az anti-cheat.
- **Kapcsolók játékonként** (Steam, Heroic), a futó és a telepített játékoknál is:
  - **FSR 4 jelző** (`PROTON_FSR4_INDICATOR=1`): vízjel, ha az FSR 4 ténylegesen fut.
  - **OptiScaler** (`PROTON_USE_OPTISCALER=1`): a Proton induláskor letölti a legújabb OptiScalert,
    ellenőrzi, és a játék prefixébe teszi (a játék mappájába nem ír). Játék közben az Insert
    billentyűvel nyílik a menüje, ahol az FSR (FSR 4-es kártyán FSR 4 is) beállítható. Akkor ér
    valamit, ha a játék DLSS-t, XeSS-t vagy DLL-ként szállított FSR-t kínál: a játékba fordított
    FSR-t nem cseréli, ilyenkor a játék menüjében a DLSS-t vagy a XeSS-t kell választani.
    Anti-cheattel rendelkező játéknál a program bekapcsolás előtt rákérdez.

  Mindkettőhöz Proton-CachyOS vagy GE-Proton kell.

  Ha a játék vagy a launcher éppen fut, a program felajánlja az azonnali érvényesítést: jóváhagyás
  után leállítja a játékot (a nem mentett állás elvész), bezárja a Heroicot vagy a Steamet, beírja
  a beállítást, majd újraindítja a launchert és a játékot. Ha a launcher más játékot is futtat,
  nem csinálja meg.

## Képernyőképek

**Teljesítmény:** GPU- és CPU-terhelés, VRAM, hőmérséklet és fogyasztás játék közben.

![Teljesítménygrafikon](docs/teljesitmeny.png)

**Telepített játékok:** felskálázók, FSR 4-es cserélhetőség és OptiScaler-alkalmasság játékonként.

![Telepített játékok listája](docs/telepitett-jatekok.png)

## Követelmények

- Linux, Python 3.10 vagy újabb
- PySide6 (a parancssori módhoz nem kell)
- `lspci` a GPU nevéhez (elhagyható)

A GPU-adatok AMD kártyával (`amdgpu`) működnek. A Steam és a Heroic natív csomagját ismeri,
a Flatpak-változatot nem. CachyOS-en, Radeon RX 9070 sorozatú kártyával készült; más rendszeren nincs tesztelve.

## Telepítés

```sh
# Arch / CachyOS
sudo pacman -S pyside6
# más rendszeren: pip install PySide6-Essentials

git clone https://github.com/aky82hun/game-inspector.git
cd game-inspector
./game_inspector.py
```

Csomagként is telepíthető, ekkor a `game-inspector` parancs bárhonnan indítja
(a `[gui]` a PySide6-ot is telepíti; parancssori módhoz elhagyható):

```sh
pipx install "./game-inspector[gui]"
```

## Indítás menüből

A repó mappájában egyszer futtasd le ezt, és a Game Inspector megjelenik az alkalmazásmenüben
(KDE, GNOME és a többi asztali környezet is ezt a szabványos helyet olvassa):

```sh
mkdir -p ~/.local/share/applications ~/.local/share/icons/hicolor/scalable/apps
cp icons/game-inspector.svg ~/.local/share/icons/hicolor/scalable/apps/
# ha van régi ikon-gyorsítótár, frissíteni kell, különben az új ikon nem látszik
[ -f ~/.local/share/icons/hicolor/icon-theme.cache ] && gtk-update-icon-cache -f -t ~/.local/share/icons/hicolor
cat > ~/.local/share/applications/game-inspector.desktop <<EOF
[Desktop Entry]
Type=Application
Name=Game Inspector
Comment=Futó és telepített játékok felskálázói, OptiScaler és FSR 4 kapcsolók
Exec=$PWD/game_inspector.py
Icon=game-inspector
Terminal=false
Categories=Game;
Keywords=dll;fsr;dlss;xess;proton;optiscaler;
EOF
```

A menüben keress rá: **Game Inspector**. Innen a tálcára vagy az asztalra is kitűzheted.
Ha később áthelyezed a repó mappáját, futtasd le újra az új helyről.

## Parancssor

| Parancs | Eredmény |
|---|---|
| `./game_inspector.py` | grafikus ablak |
| `./game_inspector.py --list` | futó játékok |
| `./game_inspector.py --first` | jelentés az első futó játékról |
| `./game_inspector.py --pid 1234` | jelentés egy adott folyamatról |
| `./game_inspector.py --installed` | telepített játékok és felskálázóik |

A jelentéshez `--all` (rendszer-DLL-ek is) vagy `--json`, a telepítettek listájához `--json` adható.

## Jó tudni

- A betöltött DLL azt mutatja, mi érhető el, nem azt, hogy a játék menüjében mi van kiválasztva.
  Hogy az FSR 4 ténylegesen fut-e, azt az FSR 4 jelző vízjele mutatja meg.
- A játékba fordított FSR 2/3-at a program a Unity-játékok metaadataiban és a nagy exe-kben
  keresi, ezért a telepített játékok átnézése néhány másodpercig tart. Más beépített
  felskálázó (például az Unreal TSR-je, a TAAU vagy az FSR 1) nem látszik. Egy játékban a
  beépített FSR mellett FSR DLL is lehet (például a No Rest for the Wicked mindkettőt tartalmazza);
  ilyenkor a DLL-es utat a Proton FSR 4-re cserélheti.
- A program a játékok fájljait csak olvassa. A kapcsolók a Steam indítási opcióiba vagy a Heroic
  játékonkénti környezeti változói közé írnak, csak akkor, amikor a launcher nem fut. Előtte
  mentést készít ide: `~/.local/state/game-inspector/backups`. Kikapcsoláskor az eredeti
  beállítás áll vissza.
- A futó játékot és a launchert csak az azonnali érvényesítés állítja le, és csak a jóváhagyásod után.
- Az OptiScaler online, anti-cheattel védett játékban kitiltást okozhat.
- A mentett jelentés tartalmazza a mappák útvonalát, így a felhasználónevedet is. Megosztás előtt nézd át.

## Tesztek

```sh
python3 -m unittest
ruff check
mypy .
```

A GitHub Actions minden feltöltésnél lefuttatja mindhármat (Ubuntu, Python 3.10 és 3.13).

A README képernyőképei a `tools/screenshot.py` szkripttel készülnek (képernyő nélkül is:
`QT_QPA_PLATFORM=offscreen`).

## Licenc

[MIT](LICENSE)
