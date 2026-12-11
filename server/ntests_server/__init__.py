"""The ntests cloud service.

It holds what is shared between people, PCs and the company: accounts, orgs, devices, licences, health and the audit log.
It never drives a browser and never sees a test login; that all stays on the user's PC (see docs/SERVER.md).
"""

__version__ = '0.1.0'

# The desktop-to-server contract. The server accepts this version and the one before it, so an older desktop keeps
# working while it updates.
CONTRACT_VERSION = 1
