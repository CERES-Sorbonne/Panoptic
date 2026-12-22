from panoptic.console_encoding import force_utf8_output
force_utf8_output()

from panoptic.macos_openmp import ensure_single_openmp
ensure_single_openmp()

import os

import click

from panoptic.config import ConfigError, load_config, set_config
from panoptic.core.panoptic.panoptic import Panoptic
from panoptic.core.plugin.plugin_installer import SOURCE_GIT, SOURCE_PATH, SOURCE_PIP
from panoptic.main import get_db_path, start

SOURCE_CHOICES = [SOURCE_PIP, SOURCE_GIT, SOURCE_PATH]

# plugin vision par défaut : même nom / source que celui enregistré par le front (FirstModal)
VISION_NAME = 'PanopticML'
VISION_SOURCE = 'panopticml'


def _open_panoptic() -> Panoptic:
    panoptic = Panoptic(get_db_path())
    panoptic.start()
    return panoptic


@click.group(invoke_without_command=True)
@click.option('--config', 'config_path', metavar='FICHIER', type=click.Path(dir_okay=False),
              help='Fichier de configuration TOML (sinon PANOPTIC_CONFIG, sinon ~/.panoptic/panoptic_config.toml)')
@click.option('--db', 'db_path', metavar='CHEMIN',
              help='Base Panoptic principale (fichier .db ou dossier). Par défaut : ~/.panoptic/panoptic.db')
@click.option('--host', metavar='ADRESSE',
              help='Adresse d\'écoute. Par défaut : 127.0.0.1 (cette machine seulement) ; 0.0.0.0 ouvre au réseau, sans mot de passe')
@click.option('--dry', is_flag=True, help='Run setup then exit without starting the server (CI checks)')
@click.pass_context
def cli(ctx, config_path, db_path, host, dry):
    """Panoptic CLI

    Sans arguments, lance l'API Panoptic.
    Avec des commandes, utilise le CLI.
    """
    try:
        config = load_config(config_path, db=db_path, host=host)
    except ConfigError as e:
        raise click.ClickException(str(e))
    set_config(config)
    # through the env so child processes (plugins, migration tool) use the same settings
    if config_path:
        os.environ['PANOPTIC_CONFIG'] = os.path.abspath(config_path)
    os.environ['PANOPTIC_DB'] = config.db
    if ctx.invoked_subcommand is not None:
        return
    if dry:
        click.echo("Mode dry : configuration puis arrêt sans démarrer le serveur")
        click.echo(f"Base : {get_db_path()}")
        _open_panoptic().close()
        click.secho("✓ Panoptic est correctement installé", fg='green')
        return
    click.echo(f"Lancement de Panoptic (base : {get_db_path()})...")
    start()


@cli.group()
def plugins():
    """Gestion des plugins Panoptic"""
    pass


@plugins.command()
@click.argument('name')
@click.option('--source', '-s', help='Source du plugin (nom pip, URL git, chemin local)')
@click.option('--type', '-t', 'source_type',
              type=click.Choice(SOURCE_CHOICES, case_sensitive=False),
              help='Type de source')
def add(name: str, source: str | None, source_type: str | None):
    """Ajouter un plugin

    Exemples:
        panoptic plugins add vision  # Installe le plugin vision par défaut
        panoptic plugins add mon-plugin --source https://... --type git
    """
    # Cas spécial : plugin vision par défaut
    if name.lower() == 'vision' and not source and not source_type:
        name, source, source_type = VISION_NAME, VISION_SOURCE, SOURCE_PIP
    elif not source or not source_type:
        raise click.UsageError("Les options --source et --type sont requises (sauf pour 'vision')")

    panoptic = _open_panoptic()
    try:
        existing = panoptic.find_plugin(name, source, source_type.lower())
        if existing:
            click.secho(f"✓ Plugin {existing.id} déjà installé", fg='green')
            return
        click.echo(f"Installation du plugin {name}...")
        panoptic.add_plugin(name, source, source_type.lower())
        click.secho(f"✓ Plugin {name} ajouté avec succès!", fg='green')
    finally:
        panoptic.close()


@plugins.command('list')
def list_plugins():
    """Lister les plugins installés"""
    panoptic = _open_panoptic()
    try:
        for plugin in panoptic.get_plugins():
            click.secho(f"Name: {plugin.id}", fg='green')
            click.secho(f"Type: {plugin.source_type}", fg='green')
            click.secho(f"Source: {plugin.source_path}", fg='green')
            click.secho("==================")
    finally:
        panoptic.close()


if __name__ == '__main__':
    cli()
