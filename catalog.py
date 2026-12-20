"""Ismert fájlok és minták: modulok, felskálázók, anti-cheat, kihagyandó folyamatok."""

import re

# Ismert modulok: (regex a kisbetűs fájlnévre, kategória, megnevezés)
UPSCALER, FRAMEGEN = "Felskálázó", "Frame generation"
GRAPHICS, OVERLAY, SYSTEM = "Grafikai API", "Overlay / mod", "Rendszer"
_KNOWN_SOURCE = [
    (r"amdxcffx64\.dll", UPSCALER, "AMD FSR 4 driver DLL"),
    (r"amd_fidelityfx_upscaler_.*\.dll", UPSCALER, "AMD FSR felskálázó"),
    (r"amd_fidelityfx_framegeneration_.*\.dll", FRAMEGEN, "AMD FSR frame generation"),
    (r"amd_fidelityfx_loader_.*\.dll", UPSCALER, "AMD FidelityFX betöltő"),
    (r"amd_fidelityfx_(dx12|vk)\.dll", UPSCALER, "AMD FSR 3.1 (felskálázó + FG)"),
    (r"ffx_frameinterpolation.*\.dll", FRAMEGEN, "AMD FSR 3 frame interpolation"),
    (r"ffx_fsr.*\.dll", UPSCALER, "AMD FSR 2/3"),
    (r"nvngx_dlssg\.dll", FRAMEGEN, "NVIDIA DLSS Frame Generation"),
    (r"nvngx_dlssd\.dll", UPSCALER, "NVIDIA DLSS Ray Reconstruction"),
    (r"nvngx_dlss\.dll", UPSCALER, "NVIDIA DLSS Super Resolution"),
    (r"_?nvngx\.dll", UPSCALER, "NVIDIA NGX betöltő"),
    (r"sl\.dlss_g\.dll", FRAMEGEN, "Streamline DLSS-G"),
    (r"sl\..*\.dll", UPSCALER, "NVIDIA Streamline"),
    (r"libxess_fg\.dll", FRAMEGEN, "Intel XeSS Frame Generation"),
    (r"libxess.*\.dll", UPSCALER, "Intel XeSS"),
    (r"libxell\.dll", "Késleltetés", "Intel XeLL"),
    (r"d3d12(core)?\.dll", GRAPHICS, "Direct3D 12"),
    (r"d3d11\.dll", GRAPHICS, "Direct3D 11"),
    (r"d3d10(core|_1)?\.dll", GRAPHICS, "Direct3D 10"),
    (r"d3d9\.dll", GRAPHICS, "Direct3D 9"),
    (r"d3d8\.dll", GRAPHICS, "Direct3D 8"),
    (r"dxgi\.dll", GRAPHICS, "DXGI"),
    (r"amdxc64\.dll", GRAPHICS, "AMD D3D bővítmények (Proton)"),
    (r"nvapi64\.dll", GRAPHICS, "NVAPI"),
    (r"(opengl32|vulkan-1|winevulkan)\.dll", GRAPHICS, "OpenGL / Vulkan"),
    (r"libvulkan_.*\.so.*", GRAPHICS, "Vulkan driver"),
    (r"libgallium.*\.so.*", GRAPHICS, "Mesa Gallium"),
    (r"libmangohud.*\.so.*", OVERLAY, "MangoHud"),
    (r"libvkbasalt.*\.so.*", OVERLAY, "vkBasalt"),
    (r"liblsfg-vk.*\.so.*", OVERLAY, "Lossless Scaling FG (lsfg-vk)"),
    (r"gameoverlayrenderer.*", OVERLAY, "Steam overlay"),
    (r"libvklayer_.*gamescope.*\.so.*", OVERLAY, "gamescope WSI"),
    (r"optiscaler.*\.dll", OVERLAY, "OptiScaler"),
    (r"(easyanticheat|eac).*", "Anti-cheat", "Easy Anti-Cheat"),
    (r"beclient.*\.dll", "Anti-cheat", "BattlEye"),
    (r"steam_api(64)?\.dll|libsteam_api\.so", "Platform", "Steamworks"),
    (r"eossdk.*", "Platform", "Epic Online Services"),
    (r"galaxy(64)?\.dll", "Platform", "GOG Galaxy"),
    (r"gfsdk_aftermath.*\.dll", "Diagnosztika", "NVIDIA Aftermath"),
    (r"physx.*\.dll", "Fizika", "PhysX"),
    (r"(ak[A-Za-z]+|wwise.*)\.dll", "Hang", "Wwise"),
    (r"fmod.*", "Hang", "FMOD"),
    (r"bink2w64\.dll", "Videó", "Bink Video"),
    (r"unityplayer\.(dll|so)", "Motor", "Unity"),
]
KNOWN = [(re.compile(p + r"\Z", re.I), category, label) for p, category, label in _KNOWN_SOURCE]

ENV_PREFIXES = (
    "PROTON", "WINE", "DXVK", "VKD3D", "MESA", "RADV", "AMD_", "ACO_", "VK_",
    "MANGOHUD", "ENABLE_", "DISABLE_", "GAMESCOPE", "STEAM_COMPAT", "SteamAppId",
    "SteamGameId", "UMU", "GAMEID", "STORE", "HEROIC", "LUTRIS", "LSFG",
    "OPTISCALER", "SDL_", "__GL", "LD_PRELOAD", "DRI_PRIME", "FSR_",
)
SECRET = re.compile(r"(auth|token|passw|secret|ticket|credential|api_?key|login)", re.I)
MODULE_RE = re.compile(r"\.(dll|exe|drv|sys|asi|ocx|cpl|ax|acm)$|\.so(\.[\w.]+)?$", re.I)
WIN_EXE = re.compile(r"^[A-Za-z]:[\\/].*\.exe$", re.I)
IGNORED_EXE = re.compile(
    r"(crash|redist|setup|unins|webhelper|launcherhelper|prereq)"
    r"|^(umu|steam|explorer|services|winedevice|plugplay|svchost|rpcss|tabtip|"
    r"conhost|start|wineboot|rundll32|xalia|iexplore|cmd|steamservice|"
    r"epicgameslauncher|eosoverlayrenderer.*)\.exe$", re.I)

# A felskálázó DLL-ek mintái: a kapcsolók értékelése, a telepítettek oszlopai és az
# összegzés is ezt használja. A minta a fájlnév elejére illeszkedik, kis- és nagybetűtől függetlenül.
UPSCALER_DLLS = {
    "DLSS": r"nvngx_dlss\.dll",
    "XeSS": r"libxess(_dx11)?\.dll",
    "FSR": r"amd_fidelityfx_(upscaler_|dx12|vk)|ffx_fsr",          # bármely FSR 2/3/3.1/4 DLL
    "FSR 3.1+": r"amd_fidelityfx_(dx12|vk|upscaler_dx12)\.dll",   # amit az OptiScaler fogadni tud
    "FSR 2/3": r"ffx_fsr",
    "Frame gen": r"amd_fidelityfx_framegen|ffx_frameinterp|nvngx_dlssg|libxess_fg",
}


def is_dll(kind: str, name: str) -> bool:
    """Illeszkedik-e a fájlnév az UPSCALER_DLLS adott fajtájára."""
    return re.match(UPSCALER_DLLS[kind], name, re.I) is not None


# Egy prefixben a grafikát betöltő folyamat a valódi játék (nem az indítója).
GRAPHICS_DLL = re.compile(r"/(d3d(8|9|10core|11|12|12core)|dxgi|vulkan-1|opengl32)\.dll$", re.I)

ANTICHEAT = [
    (re.compile(r"(easyanticheat.*|start_protected_game)(\.(exe|dll|sys))?\Z", re.I), "Easy Anti-Cheat"),
    (re.compile(r"(beservice(_x64)?\.exe|beclient(_x64)?\.dll|battleye.*)\Z", re.I), "BattlEye"),
]

# A játékba fordított FSR 2/3 jellemző szövegei, és a nagy exe-k közül kihagyandók
EMBEDDED_MARKERS = rb"Fsr3Upscaler|FSR3UPSCALER_|ffxFsr3|Fsr2Context|FFX_FSR2_|ffxFsr2"
SKIP_EXE = re.compile(r"(crash|redist|setup|unins|launcher|prereq|vc_?redist|dxsetup)", re.I)
