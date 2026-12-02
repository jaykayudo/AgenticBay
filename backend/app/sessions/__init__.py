"""Sessions and jobs as database state machines (D-25, D-23, D-52, C-9).

- `states`   the session and job state machines and command gating
- `service`  creating, connecting and closing sessions; opening jobs
- `jobs`     every job transition, with its protocol messages, notifications and outbox events
- `messages` the persisted message log (`session_messages`)
- `outbound` messages to the user agent and service agent, delivered after commit
- `relay`    sockets across web instances, with offline replay in `seq` order
- `cache`    the Redis copy of a session row
"""
