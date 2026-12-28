# Her model engine

Cerys works with the models you have in Ollama or as files ([INSTALL.md](INSTALL.md#2-a-model)). This page is about the other way: Strata, an engine for running a model that is bigger than your graphics
card, by keeping the busy parts on the card and the rest in memory and on the disk. It is somebody else's program and isn't part of this repository.

With it, Cerys gets:

- **a copy of her own**, with a list of sums to check it against, so an update of Strata never changes her by surprise. There is one for each Strata version her models need, side by side;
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
   name = "the-model"          # its name, as `.venv/bin/python scripts/use_model.py --all` lists it

   [engine]
   strata_root = "~/.local/share/strata"
   ```
3. Make her own copy, and the key and settings for it:

   ```bash
   cd ~/cerys/assistant
   .venv/bin/python scripts/setup_engine.py --verify
   ```
4. Turn it on.

   ```bash
   cp systemd/cerys-engine.{service,socket} ~/.config/systemd/user/
   systemctl --user daemon-reload && systemctl --user enable --now cerys-engine.socket
   ```

## Swapping her model

`/model` lists what she can run, `/model <number>` switches her, `/model undo` goes back. A new model is tried out before the old one is let go: if it doesn't load, she stays as she was.
`/model test` shows whether it calls her tools, whether it claims things it didn't do, and how fast it is.

Every other model you set up in Strata is on the list too, whichever version of Strata it was: in Settings > Models, on the phone, and in `/model`. One click on "Use" makes her a copy of that version if she has none, checks its
engine for network code, tests the model and switches. If the engine could use the network, or the model doesn't answer or can't use tools, she keeps the model she has, and the list says why.

A model that is bigger than the graphics card keeps the rest in memory. `ram_keep_gb` under `[engine]` says how much stays free for your other programs (6 GB).

A copy takes no room on btrfs, or on XFS with reflinks. On other file systems it is a full one, and you are told how many GB before you click.
