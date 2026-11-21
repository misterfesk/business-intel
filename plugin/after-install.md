# Client homework is installed

To use it, open a chat and type:

    /biz

followed by the name of the company or person you are preparing for, for
example `/biz Acme Ltd`. You will be asked one short question at a time,
and the research runs behind the scenes.

With no search method set up, searches run through a free public endpoint
(Keenable, with Firecrawl's free public endpoint as a backup if the first
cannot be reached) so research works straight away.

During install you may have chosen a web search method and, if that
method needs one, been asked for a free search key in a secure prompt.
That key is never shown to the assistant. Web research works without a
key. To change a method or key you already saved, edit those values in
your Hermes home `.env` file and restart Hermes (re-running install only
prompts for values not yet saved) — never paste a key into chat.
