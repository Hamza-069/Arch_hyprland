# User-local tool paths, resolved from $HOME at startup.
# --global keeps fish from writing machine-specific paths into fish_variables.
fish_add_path --global -- "$HOME/.npm-global/bin" "$HOME/.grok/bin" "$HOME/.cargo/bin"
