# Her model engine

Cerys works with the models you have in Ollama or as files ([INSTALL.md](INSTALL.md#2-a-model)). This page is about the other way: Strata, an engine for running a model that is bigger than your graphics
card, by keeping the busy parts on the card and the rest in memory and on the disk. It is somebody else's program and isn't part of this repository.

With it, Cerys gets:

- **a copy of her own**, pinned to one version and checked against its list of sums, so an update of Strata never changes her by surprise;
- **a network of her own**: the engine runs in a network namespace with nothing in it. The one way in is `127.0.0.1:8191`;
- **three slots** to switch between with `/model 1`, `2` and `3`, everywhere at once;
- **loading on demand**: after half an hour without a question it frees the graphics card.

## Setting it up

1. Install Strata, and run a model in it once, so that it is prepared.
2. In `assistant/config/settings.toml`:

   ```toml
   [model]
   base_url = "http://127.0.0.1:8191/v1"
   key_file = "~/.config/cerys/engine.env"

   [engine]
   pin_dir = "~/.local/share/cerys/engines/strata-0.1.84"     # the version you have
   strata_root = "~/.local/share/strata"
   ```
3. Make her own copy, and the key and settings for it:

   ```bash
   cd ~/cerys/assistant
   .venv/bin/python scripts/new_pin.py             # says what it would do
   .venv/bin/python scripts/new_pin.py --apply
   .venv/bin/python scripts/setup_engine.py --verify
   ```
4. Turn it on. The version is also in the paths of the service file.

   ```bash
   cp systemd/cerys-engine.{service,socket} ~/.config/systemd/user/
   systemctl --user daemon-reload && systemctl --user enable --now cerys-engine.socket
   ```

## Swapping her model

`/model` lists what she can run, `/model <number>` switches her, `/model undo` goes back. A new model is tried out before the old one is let go: if it doesn't load, she stays as she was.
`/model test` shows whether it calls her tools, whether it claims things it didn't do, and how fast it is.

A model that a newer Strata prepared needs a newer copy first: `scripts/new_pin.py` makes one, checks the program for network code, and says so if something looks different.
