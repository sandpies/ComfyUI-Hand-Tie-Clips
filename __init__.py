"""Hand Tie Clips — native MiniMax H3 Ref2VA continuation for ComfyUI."""
from .h3_ref_chain import NODE_CLASS_MAPPINGS, NODE_DISPLAY_NAME_MAPPINGS
from .preview_node import (
    NODE_CLASS_MAPPINGS as _PREVIEW_NODES,
    NODE_DISPLAY_NAME_MAPPINGS as _PREVIEW_NAMES,
)
from .tone import (
    NODE_CLASS_MAPPINGS as _TONE_NODES,
    NODE_DISPLAY_NAME_MAPPINGS as _TONE_NAMES,
)
from .h3_cache_node import (
    NODE_CLASS_MAPPINGS as _CACHE_NODES,
    NODE_DISPLAY_NAME_MAPPINGS as _CACHE_NAMES,
)
from .refmod_builder import (
    NODE_CLASS_MAPPINGS as _REFMOD_NODES,
    NODE_DISPLAY_NAME_MAPPINGS as _REFMOD_NAMES,
)
from .mv_studio import (
    NODE_CLASS_MAPPINGS as _MV_NODES,
    NODE_DISPLAY_NAME_MAPPINGS as _MV_NAMES,
)
from .tiled_upsampler import (
    NODE_CLASS_MAPPINGS as _TILED_NODES,
    NODE_DISPLAY_NAME_MAPPINGS as _TILED_NAMES,
    register_folder as _tiled_register_folder,
)
from .video_upsampler import (
    NODE_CLASS_MAPPINGS as _VIDEO_UP_NODES,
    NODE_DISPLAY_NAME_MAPPINGS as _VIDEO_UP_NAMES,
)
try:
    # PyAV is ComfyUI's own dependency; a missing or broken one costs only this node.
    from .save_video import (
        NODE_CLASS_MAPPINGS as _SAVE_NODES,
        NODE_DISPLAY_NAME_MAPPINGS as _SAVE_NAMES,
    )
except Exception as _e:  # noqa: BLE001
    print(f"[HandTieClips] HTC Save Video not loaded: {_e!r}", flush=True)
    _SAVE_NODES, _SAVE_NAMES = {}, {}
from . import refmod as _refmod

from .token_lora import (
    NODE_CLASS_MAPPINGS as _TOKEN_LORA_NODES,
    NODE_DISPLAY_NAME_MAPPINGS as _TOKEN_LORA_NAMES,
)
from .sandtie_node import (
    NODE_CLASS_MAPPINGS as _SANDTIE_NODES,
    NODE_DISPLAY_NAME_MAPPINGS as _SANDTIE_NAMES,
)
from .steering_dials import (
    NODE_CLASS_MAPPINGS as _STEERING_DIAL_NODES,
    NODE_DISPLAY_NAME_MAPPINGS as _STEERING_DIAL_NAMES,
)
from .htc_adaln import (
    NODE_CLASS_MAPPINGS as _ADALN_NODES,
    NODE_DISPLAY_NAME_MAPPINGS as _ADALN_NAMES,
)
from .sparse_attn import (
    NODE_CLASS_MAPPINGS as _SPARSE_ATTN_NODES,
    NODE_DISPLAY_NAME_MAPPINGS as _SPARSE_ATTN_NAMES,
)
from .derope_node import (
    NODE_CLASS_MAPPINGS as _DEROPE_NODES,
    NODE_DISPLAY_NAME_MAPPINGS as _DEROPE_NAMES,
)
from .htc_patch import (
    NODE_CLASS_MAPPINGS as _PATCH_NODES,
    NODE_DISPLAY_NAME_MAPPINGS as _PATCH_NAMES,
)
from .hop_fix_node import (
    NODE_CLASS_MAPPINGS as _HOP_FIX_NODES,
    NODE_DISPLAY_NAME_MAPPINGS as _HOP_FIX_NAMES,
)
NODE_CLASS_MAPPINGS.update(_HOP_FIX_NODES)
NODE_DISPLAY_NAME_MAPPINGS.update(_HOP_FIX_NAMES)
NODE_CLASS_MAPPINGS.update(_TOKEN_LORA_NODES)
NODE_DISPLAY_NAME_MAPPINGS.update(_TOKEN_LORA_NAMES)
NODE_CLASS_MAPPINGS.update(_SANDTIE_NODES)
NODE_DISPLAY_NAME_MAPPINGS.update(_SANDTIE_NAMES)
NODE_CLASS_MAPPINGS.update(_STEERING_DIAL_NODES)
NODE_DISPLAY_NAME_MAPPINGS.update(_STEERING_DIAL_NAMES)
NODE_CLASS_MAPPINGS.update(_ADALN_NODES)
NODE_DISPLAY_NAME_MAPPINGS.update(_ADALN_NAMES)
NODE_CLASS_MAPPINGS.update(_SPARSE_ATTN_NODES)
NODE_DISPLAY_NAME_MAPPINGS.update(_SPARSE_ATTN_NAMES)
NODE_CLASS_MAPPINGS.update(_DEROPE_NODES)
NODE_DISPLAY_NAME_MAPPINGS.update(_DEROPE_NAMES)
NODE_CLASS_MAPPINGS.update(_PATCH_NODES)
NODE_DISPLAY_NAME_MAPPINGS.update(_PATCH_NAMES)
NODE_CLASS_MAPPINGS.update(_PREVIEW_NODES)
NODE_DISPLAY_NAME_MAPPINGS.update(_PREVIEW_NAMES)
NODE_CLASS_MAPPINGS.update(_TONE_NODES)
NODE_DISPLAY_NAME_MAPPINGS.update(_TONE_NAMES)
NODE_CLASS_MAPPINGS.update(_CACHE_NODES)
NODE_DISPLAY_NAME_MAPPINGS.update(_CACHE_NAMES)
NODE_CLASS_MAPPINGS.update(_REFMOD_NODES)
NODE_DISPLAY_NAME_MAPPINGS.update(_REFMOD_NAMES)
NODE_CLASS_MAPPINGS.update(_MV_NODES)
NODE_DISPLAY_NAME_MAPPINGS.update(_MV_NAMES)
_refmod.register_folder()
NODE_CLASS_MAPPINGS.update(_TILED_NODES)
NODE_DISPLAY_NAME_MAPPINGS.update(_TILED_NAMES)
_tiled_register_folder()
NODE_CLASS_MAPPINGS.update(_VIDEO_UP_NODES)
NODE_DISPLAY_NAME_MAPPINGS.update(_VIDEO_UP_NAMES)
NODE_CLASS_MAPPINGS.update(_SAVE_NODES)
NODE_DISPLAY_NAME_MAPPINGS.update(_SAVE_NAMES)
try:
    # Core SAM3 (comfy_extras.nodes_sam3) is imported only when the node runs.
    from .sam3_track import (
        NODE_CLASS_MAPPINGS as _SAM3_NODES,
        NODE_DISPLAY_NAME_MAPPINGS as _SAM3_NAMES,
    )
    NODE_CLASS_MAPPINGS.update(_SAM3_NODES)
    NODE_DISPLAY_NAME_MAPPINGS.update(_SAM3_NAMES)
except Exception as _e:  # noqa: BLE001
    print(f"[HandTieClips] HTC SAM3 People Track not loaded: {_e!r}", flush=True)

# The editor's dropdowns are served from directives.VOCAB rather than copied
# into JS. A failure here costs the dropdowns their tooltips, not the node, so
# it must never stop the pack from loading.
try:
    from . import routes as _routes
    _routes.register()
except Exception as _exc:  # noqa: BLE001
    print(f"[HandTieClips] vocab route not registered: {_exc!r}", flush=True)

# Downloads tab / RUN drawer / htc_fetch.py share one manifest. Never blocks loading.
try:
    from . import downloads as _downloads
    if _downloads.register():
        _n = len(_downloads.load_manifest()["entries"])
        print(f"[HandTieClips] downloads: manifest {_n} files, route /htc/downloads", flush=True)
except Exception as _exc:  # noqa: BLE001
    print(f"[HandTieClips] downloads route not registered: {_exc!r}", flush=True)

WEB_DIRECTORY = "./js"

__all__ = ["NODE_CLASS_MAPPINGS", "NODE_DISPLAY_NAME_MAPPINGS", "WEB_DIRECTORY"]
