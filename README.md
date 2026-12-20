# Game Inspector

Linuxos (PySide6) program, amely megmutatja, milyen DLL-eket és felskálázókat (FSR, DLSS, XeSS)
használ egy Protonnal vagy Wine-nal futó játék.

## Mit tud?

- **Futó játékok:** betöltött DLL-ek verzióval és forrással, grafikai API, motor, Proton-verzió,
  környezeti változók, FSR 4 upgrade felismerése.
- **Teljesítmény:** GPU- és CPU-terhelés, VRAM, hőmérséklet, fogyasztás és memória grafikonon,
  CSV-mentéssel.
- **Telepített játékok:** a Steam és a Heroic játékaiban található felskálázó DLL-ek és a beállított Proton.
- **FSR 4 jelző:** játékonként be- és kikapcsolható `PROTON_FSR4_INDICATOR=1` (Steam, Heroic).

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
# más rendszeren: pip install PySide6

git clone https://github.com/aky82hun/game-inspector.git
cd game-inspector
./game_inspector.py
```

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
- A játékba fordított felskálázó (például FSR 2 vagy TSR) nem látszik, mert nincs külön DLL-je.
- A futó játékhoz a program nem nyúl hozzá. Egyedül az FSR 4 jelző kapcsolója ír fájlba: a Steam
  vagy a Heroic játékonkénti beállításába, csak akkor, amikor a launcher nem fut. Előtte mentést
  készít ide: `~/.local/state/game-inspector/backups`.
- A mentett jelentés tartalmazza a mappák útvonalát, így a felhasználónevedet is. Megosztás előtt nézd át.

## Tesztek

```sh
python3 -m unittest
```

## Licenc

[MIT](LICENSE)
