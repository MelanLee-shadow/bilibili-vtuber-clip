"""Old path of the deployed-code-root resolver; the one definition is models/deployed_code_root.py.

Hosts and shell consumers that still run this file (`python3 <repo>/src/autoslice/deployed_code_root.py --base X`
or `python3 -m src.autoslice.deployed_code_root`) get the same output as from the new home.  In-repo code imports
`src.autoslice.models.deployed_code_root`.
"""

if __package__:
    from .models.deployed_code_root import (
        DEFAULT_RUNTIME_BASE as DEFAULT_RUNTIME_BASE,
        DeployedCodeRootError as DeployedCodeRootError,
        _EXECUTING_REPO as _EXECUTING_REPO,
        _VERSION_ENV as _VERSION_ENV,
        _VERSION_TARGET_RX as _VERSION_TARGET_RX,
        deployed_code_root as deployed_code_root,
        deployed_code_root_bootstrap as deployed_code_root_bootstrap,
        deployed_code_root_reference as deployed_code_root_reference,
        main as main,
    )

    if __name__ == "__main__":
        main()
else:  # run or loaded by file path, outside any package (stdlib only, as on a bare host): execute the new home by path
    import runpy
    from pathlib import Path

    globals().update({
        name: value
        for name, value in runpy.run_path(
            str(Path(__file__).resolve().parent / "models" / "deployed_code_root.py"), run_name=__name__
        ).items()
        if not name.startswith("__")
    })
