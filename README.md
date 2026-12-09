The abstract API I use to generate my website from marimo notebooks.

[Publish one notebook as an HTML-only page and an interactive widget page](examples/recorded_article/README.md) with `marimo-export`.

<img width="3288" height="1662" alt="image" src="https://github.com/user-attachments/assets/d19f15db-d495-48f7-8ae7-daa67d7c02ff" />


- API: `./src/marimo_website_api/api.py`
- Implementation: `./src/marimo_website_api/adapter.py`


# Context

I have written about [the need for a good export API for marimo](https://github.com/marimo-team/marimo/discussions/10268). 
Some work has been done, for example [marimo-export](https://marimo-team.github.io/marimo-export/) and [marimo-studio](https://marimo.io/blog/introducing-marimo-studio).

The team behind marimo is working on a [host protocol](https://github.com/marimo-team/marimo/blob/main/protocols/host/spec.md), which will provide a solid foundation for exporting notebook outputs.

In the meantime, I still need to work on my website. That's why I created my **API for static site generation from marimo notebooks**.

# Note to maintainers

Thanks for making marimo great.

Here is my ask: once the host API is in alpha, ask Claude to implement my API using the new `host protocol`, and check if the implementation is concise enough.
This may help you see requirements you did not foresee.

I really hope this will provide useful feedback 💖.


# AI use

Claude is still not superhuman at creating APIs that are a joy to work with. So I gave a lot of feedback and inspected manually the proposed API.
Comments are Claude's.

