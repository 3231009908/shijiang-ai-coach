# Contributing

Thanks for helping improve 试讲镜.

1. Create a focused branch and keep personal recordings or provider
   credentials out of the repository.
2. Run `python -m unittest discover -s server/tests -v`.
3. Run `npm ci && npm run build` in `web/`.
4. Describe user-visible behavior, configuration changes, and privacy impact in
   the pull request.

Synthetic fixtures are welcome under `examples/`. Do not contribute recordings
or transcripts unless you own them and have explicit permission to publish
them.
