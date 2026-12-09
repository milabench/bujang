# bujang-example-ui

An example bujang plugin with a UI extension ([Extending the UI](https://bujang.readthedocs.io/en/latest/Contributing/extending.html)): a `note`
Overview block, a Lab page, a "Data files" job tab, a card on the submit page and a purple theme.

```bash
cd ui && npm install && npm run build   # writes bujang_example_ui/ui/index.js
pip install -e .                         # registers the `example-ui` plugin
bujang serve                             # the UI loads the extension at start up
```
