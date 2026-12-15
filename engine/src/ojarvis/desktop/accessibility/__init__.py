"""L'arbre d'accessibilité du bureau (AT-SPI) : les boutons, champs et textes des fenêtres.

Les applications le publient pour les lecteurs d'écran ; Jarvis le lit pour savoir ce qu'une
fenêtre contient, sans capture ni reconnaissance d'image. Sous Wayland, les positions qu'il
donne sont peu fiables : on s'en sert pour les noms et les états, pas pour viser.
"""
