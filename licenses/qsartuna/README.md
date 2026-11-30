# QSARtuna dependency provenance

The optional integration targets MolecularAI/QSARtuna **4.0.1**, commit
`664f73e3a9f68aaf788ee6a92a4889778ddeaf84` (tag v4.0.1).

- Source: https://github.com/MolecularAI/QSARtuna/tree/664f73e3a9f68aaf788ee6a92a4889778ddeaf84
- Package metadata: https://github.com/MolecularAI/QSARtuna/blob/664f73e3a9f68aaf788ee6a92a4889778ddeaf84/pyproject.toml
- Declared license in that metadata: **Apache-2.0**.
- A standalone LICENSE/NOTICE file was not present in the inspected upstream root;
  this note records that fact and does not invent a supplied upstream license text.

DockScreen source archives contain the adapter and environment profile, not the
QSARtuna source, model weights or its Python environment. The installer obtains
the pinned source and its dependencies separately. Those dependencies retain
their respective terms. The actual environment's package versions are recorded
at installation and with every trained model. Preserve the notices supplied by
the corresponding distributions if redistributing an environment or dependency.

Paper: Mervin L et al. QSARtuna: An Automated QSAR Modeling Platform for Molecular
Property Prediction in Drug Design. *J Chem Inf Model*. 2024;64(14):5365-5374.
https://doi.org/10.1021/acs.jcim.4c00457

API inspection covered `optunaz/config/optconfig.py`, `config/buildconfig.py`,
`config/build_from_opt.py`, `three_step_opt_build_merge.py`, `descriptors.py`,
`model_writer.py`, and the split/CV implementations of that exact commit.
