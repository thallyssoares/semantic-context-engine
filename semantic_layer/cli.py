from __future__ import annotations

import os
import sys
from typing import Optional

from semantic_layer.config import load_config, SemanticEngine
from semantic_layer.models import StructuralSnapshot


def main(argv: Optional[list] = None) -> int:
    """CLI da semantic layer.

    Comandos:
      semantic sync [--profile-variants]          - descobre, compara e imprime relatório (dry-run)
      semantic sync --publish                     - idem e publica se houver mudança sem falha
      semantic inspect [--version V]              - resume o snapshot ativo ou especificado
      semantic activate V                         - rollback/roll-forward do ponteiro
      semantic overrides pull | push ARQ           - lê / valida e grava os overrides
    """
    import argparse

    parser = argparse.ArgumentParser(
        prog="semantic", description="Semantic layer for AI agents"
    )
    subparsers = parser.add_subparsers(dest="command", help="Comandos disponíveis")

    # sync
    sync_parser = subparsers.add_parser("sync", help="Sync metadados")
    sync_parser.add_argument(
        "--publish", action="store_true", help="Publicar se houver mudança viável"
    )

    # inspect
    inspect_parser = subparsers.add_parser("inspect", help="Inspect snapshot")
    inspect_parser.add_argument(
        "--version", type=str, default=None, help="Versão específica para inspecionar"
    )

    # activate
    activate_parser = subparsers.add_parser("activate", help="Ativar versão")
    activate_parser.add_argument("version", type=str, help="Versão para ativar")

    # overrides
    overrides_parser = subparsers.add_parser("overrides", help="Gerenciar overrides")
    overrides_sub = overrides_parser.add_subparsers(dest="overrides_cmd")

    overrides_pull = overrides_sub.add_parser("pull", help="Pull overrides do storage")
    overrides_pull.add_argument("file", type=str, help="Arquivo para gravar overrides")

    overrides_push = overrides_sub.add_parser("push", help="Push overrides para storage")
    overrides_push.add_argument("file", type=str, help="Arquivo com overrides para aplicar")

    args = parser.parse_args(argv)

    if not args.command:
        parser.print_help()
        return 1

    # Procurar config sem quebrar: tenta semantic.yaml cwd, depois env var, depois fallback
    config_path = None
    for candidate in ["semantic.yaml", os.path.join(os.getcwd(), "semantic.yaml")]:
        if os.path.exists(candidate):
            config_path = candidate
            break
    if config_path is None:
        # Tenta ler de variável de ambiente
        env_path = os.environ.get("SEMAPHORE_YAML_PATH", "")
        if env_path and os.path.exists(env_path):
            config_path = env_path
    if config_path is None:
        print("Erro: arquivo de configuração 'semantic.yaml' não encontrado.")
        print("Coloque semantic.yaml no diretório atual ou defina SEMAPHORE_YAML_PATH.")
        return 1

    try:
        config = load_config(config_path)
    except Exception as e:
        print(f"Erro ao carregar configuração: {e}")
        return 1

    engine = SemanticEngine(config)

    if args.command == "sync":
        report = engine.sync(publish=args.publish)
        print_json(report)
        return 0

    if args.command == "inspect":
        version = args.version
        snapshot = engine.registry.load_snapshot(version) if version else engine.registry.load_active()
        if snapshot is None:
            print("Nenhum snapshot encontrado.")
            return 1
        print_structural(snapshot)
        return 0

    if args.command == "activate":
        try:
            snapshot = engine.registry.activate_version(args.version)
            print(f"Ativado snapshot v{snapshot.version}")
            return 0
        except ValueError as e:
            print(f"Erro: {e}")
            return 1

    if args.command == "overrides":
        if args.overrides_cmd == "pull":
            import json
            storage = engine.registry.storage
            filepath = args.file
            data = storage.read_json(engine.registry.overrides_path)
            with open(filepath, "w", encoding="utf-8") as f:
                json.dump(data, f, indent=2, ensure_ascii=False)
            print(f"Overrides gravados em {filepath}")
        elif args.overrides_cmd == "push":
            import json
            filepath = args.file
            with open(filepath, "r", encoding="utf-8") as f:
                data = json.load(f)
            # Validar e gravar no storage
            from semantic_layer.models import Overrides
            overrides = Overrides(**data)
            storage = engine.registry.storage
            storage.write_json(engine.registry.overrides_path, {"overrides": data})
            print(f"Overrides aplicados a partir de {filepath}")
        return 0

    return 1


def print_json(report: dict) -> None:
    """Imprime relatório como JSON formatado."""
    import json

    print(json.dumps(report, indent=2, ensure_ascii=False))


def print_structural(snapshot: StructuralSnapshot) -> None:
    """Imprime estrutura de snapshot legível."""
    print(f"Versão: {snapshot.version}")
    print(f"Publicado em: {snapshot.published_at}")
    print(f"Objetos ({len(snapshot.objects)}):")
    for key, obj in snapshot.objects.items():
        print(f"  - {key}:")
        print(f"    FQN: {obj.fqn}")
        print(f"    Tipo: {obj.object_type}")
        print(f"    Fingerprint: {obj.fingerprint}")
        print(f"    Colunas: {list(obj.columns.keys())}")
        if obj.dependencies:
            print(f"    Dependências: {obj.dependencies}")
        if obj.variant_keys:
            print(f"    Variant keys: {[(vk.column, vk.key) for vk in obj.variant_keys]}")


if __name__ == "__main__":
    sys.exit(main())