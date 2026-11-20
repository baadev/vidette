"""Cameras added from the web app (docs/cameras-in-the-app.md).

`models` is what a managed camera is and how its RTSP address is built and kept out of
the database; `discovery` looks for cameras on the home network; `probe` tests one
stream and takes a snapshot; `supervisor` keeps one `vidette collect` per camera running;
`health` says in facts how every camera is doing; `service` ties them to the runtime.
"""
