# Game Inspector

Linuxos (PySide6) program, amely megmutatja, milyen DLL-eket és felskálázókat (FSR, DLSS, XeSS)
használ egy Protonnal vagy Wine-nal futó játék.

![Futó játék összegzése: OptiScaler aktív, FSR 4.1.2 elérhető](docs/futo-jatek.png)

## Mit tud?

- **Futó játékok:** betöltött DLL-ek verzióval és forrással, grafikai API, motor, Proton-verzió,
  környezeti változók, FSR 4 upgrade felismerése.
- **Teljesítmény:** GPU- és CPU-terhelés, VRAM, hőmérséklet, fogyasztás és memória grafikonon,
  CSV-mentéssel.
- **Telepített játékok:** a Steam és a Heroic játékaiban található felskálázó DLL-ek és a beállított Proton.
- **Kapcsolók játékonként** (Steam, Heroic), a futó és a telepített játékoknál is:
  - **FSR 4 jelző** (`PROTON_FSR4_INDICATOR=1`): vízjel, ha az FSR 4 ténylegesen fut.
  - **OptiScaler** (`PROTON_USE_OPTISCALER=1`): a Proton induláskor letölti a legújabb OptiScalert,
    ellenőrzi, és a játék prefixébe teszi (a játék mappájába nem ír). Játék közben az Insert
    billentyűvel nyílik a menüje, ahol az FSR is beállítható. Akkor ér valamit, ha a játék DLSS-t,
    XeSS-t vagy FSR-t kínál. Anti-cheattel rendelkező játéknál a program figyelmeztet.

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
- A futó játékhoz a program nem nyúl hozzá. Egyedül a kapcsolók írnak fájlba: a Steam indítási
  opcióiba vagy a Heroic játékonkénti környezeti változói közé, csak akkor, amikor a launcher nem
  fut. Előtte mentést készít ide: `~/.local/state/game-inspector/backups`. Kikapcsoláskor az
  eredeti beállítás áll vissza.
- Az OptiScaler online, anti-cheattel védett játékban kitiltást okozhat.
- A mentett jelentés tartalmazza a mappák útvonalát, így a felhasználónevedet is. Megosztás előtt nézd át.

## Tesztek

```sh
python3 -m unittest
```

## Licenc

[MIT](LICENSE)
