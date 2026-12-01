def process_sync(installation_active, repository_enabled):
    if not installation_active:
        return True
    return repository_enabled
