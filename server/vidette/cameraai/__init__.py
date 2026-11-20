"""What a camera's own detector says (onboard AI), as evidence next to Vidette's own look.

Many cameras run a small person / vehicle / animal detector of their own. Vidette asks
it while clips are recorded (`watcher`), keeps what it said on the event
(`intent.camera_ai`), and, only where the config says so (`onboard_ai: true`), lets it
change what is judged (`evidence.camera_rule`): see docs/camera-ai.md.
"""
