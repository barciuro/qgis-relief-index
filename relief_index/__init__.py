def classFactory(iface):
    from .plugin import ReliefIndexPlugin
    return ReliefIndexPlugin(iface)
