"""Platform values: a company's share count and cash/burn, one value per company shared by every user.

``state`` is the reader; ``machine`` and ``steward`` are the two writers; ``extraction`` runs background
extraction; ``basis`` holds the share-basis rules; ``cards`` is the one read that crosses workspaces. The pure rules
live in ``domain.platform_values`` and the store in ``repositories.platform_value_repo``.
"""
