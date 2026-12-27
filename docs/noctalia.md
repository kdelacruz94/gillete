# Battery widget for the Noctalia bar

The Arch package includes a local Noctalia v5 plugin (plugin API 43).
With Noctalia running and `gtk-launch` installed, run these commands once
using the default XDG data directory.

```sh
mkdir -p ~/.local/share/noctalia/plugins
ln -s /usr/share/gillete/noctalia/gillete-battery ~/.local/share/noctalia/plugins/gillete-battery
noctalia msg config-reload
noctalia msg plugins enable gillete/mouse-battery
```

Add **Gillete mouse batteries** to the bar in Noctalia settings. Include
each monitor that overrides the default widget list. The widget checks
the service every 60 seconds. The bar shows one reading, the mouse that
most needs a charge (a fresh reading wins over a stale one). Hover for
both readings and click to open Gillete. Remove the widget from the bar and disable the plugin to undo it.

## Plugin contract

Downstream desktop deployers that pin Noctalia plugins (such as
[dotfiles PR #308](https://github.com/kdelacruz94/dotfiles/pull/308)) admit
this widget as a package-managed overlay. Keep these four invariants aligned
with any packaging or README change:

1. Keep the plugin ID `gillete/mouse-battery` (never a `terminal-config/` ID
   or another existing Noctalia plugin ID).
2. Install the packaged plugin at `/usr/share/gillete/noctalia/gillete-battery/`
   with no symlinks inside, root-owned, mode `755` for directories and `644`
   for regular files only.
3. Document and use the exact symlink name `gillete-battery` pointing to the
   absolute target `/usr/share/gillete/noctalia/gillete-battery` (not a
   relative link or a copied directory).
4. Declare any additional Noctalia plugin shipped by Gillete in the dotfiles
   overlay manifest before enabling it.
