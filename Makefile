PYTHON ?= python3
INTEL_SRIOV ?= 0
ifneq ($(filter 0 1,$(INTEL_SRIOV)),$(INTEL_SRIOV))
$(error INTEL_SRIOV must be 0 or 1)
endif
export EONOX_KERNEL_DEB := $(KERNEL_DEB)
export KERNEL_INPUTS KERNEL_JOBS
IMAGE = $(PYTHON) -B scripts/image.py
# Require a deliberate opt-in for each build. Never discover a package implicitly.
INSTALLER = $(IMAGE)
ifneq ($(origin EONOX_DEBS),undefined)
ifneq ($(origin EONOX_DEBS),command line)
$(error Pass EONOX_DEBS on the make command line)
endif
ifneq ($(origin EONOXD_DEB),undefined)
$(error Choose either EONOX_DEBS or the legacy EONOXD_DEB)
endif
export EONOX_DEBS
INSTALLER = $(PYTHON) -B scripts/managed.py
else ifeq ($(origin EONOXD_DEB),command line)
export EONOXD_DEB
INSTALLER = $(PYTHON) -B scripts/managed.py
else ifneq ($(origin EONOXD_DEB),undefined)
$(error Pass EONOXD_DEB on the make command line)
endif
OPTIONS = $(if $(filter 1,$(INTEL_SRIOV)),--intel-sriov)

.PHONY: test kernel preflight iso-prepare iso inspect
test:
	$(PYTHON) -B -m unittest discover -s tests -v
kernel:
	$(IMAGE) kernel
preflight:
	$(INSTALLER) preflight
iso-prepare:
	$(INSTALLER) prepare $(OPTIONS)
iso:
	$(INSTALLER) iso $(OPTIONS)
inspect:
	$(IMAGE) inspect "$(ISO)"
