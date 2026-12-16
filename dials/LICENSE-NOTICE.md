# Steering dial files

The `.safetensors` files in this folder are prompt-difference vectors computed from the
MiniMax H3 model's own text conditioning. As derived data of MiniMax H3 they are covered
by the **MiniMax H3 Community License**, not by this repository's MIT license. Use them
under the same terms as the H3 weights you already run.

The code that makes and applies them (`steering_dials.py`) is HTC's own and MIT.

HTCSteeringDials searches this folder LAST: a dial you minted or installed yourself
(`models/loras/dials`, `models/dials`, ComfyUI-Dials) always wins over a shipped copy.
