"""Entry point of `panoptic`. Importing it does nothing."""


def cli():
    # both before anything else is imported: the second starts the interpreter again on macOS
    from panoptic.console_encoding import force_utf8_output
    force_utf8_output()
    from panoptic.macos_openmp import ensure_single_openmp
    ensure_single_openmp()
    from panoptic.commands import commands
    commands(prog_name='panoptic')


if __name__ == '__main__':
    cli()
