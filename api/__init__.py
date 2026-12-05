import sys
import logging
from api import env
from api import conf
from api import utils

# Add the StyleGAN core to the Python module path
sys.path.insert(0, str(utils.file_rel_path("../core", strict=True)))

# Read configuration and define at top level
config: conf.Config = conf.load_config(env.toml_path)

# Create a logger
logger: logging.Logger = logging.getLogger(__name__) if config.server.logger is None else logging.getLogger(config.server.logger).getChild(__name__)
if config.server.logger is None:
    logger.addHandler(logging.StreamHandler(sys.stderr))
    logger.setLevel(logging.INFO)

# Create the runtime directory
utils.mkdirp(config.server.tmp_dir)

# Limit to 1 thread for each request
import torch

torch.set_num_threads(1)
torch.set_num_interop_threads(1)

# Load all generator models in use
from api import model

models: dict[str, model.GeneratorModel] = {
    key: model.GeneratorModel.load(
        filepath=utils.resolve_path(env.toml_path.parent.joinpath(val.file) if val.relative else val.file),
        id=key,
        name=(val.name or key),
        description=val.description,
        gpu=val.gpu,
        lossy=val.lossy,
    )
    for key, val in config.models.items()
}

# Export main interface
from api import app

StyleGANFastAPI = app.StyleGANFastAPI
