PYTHON ?= python3
INTEL_SRIOV ?= 0
ifneq ($(filter 0 1,$(INTEL_SRIOV)),$(INTEL_SRIOV))
$(error INTEL_SRIOV must be 0 or 1)
endif
export EONOX_KERNEL_DEB := $(KERNEL_DEB)
export KERNEL_INPUTS KERNEL_JOBS
IMAGE = $(PYTHON) -B scripts/image.py
OPTIONS = $(if $(filter 1,$(INTEL_SRIOV)),--intel-sriov)

.PHONY: test kernel preflight iso-prepare iso inspect
test:
	$(PYTHON) -B -m unittest discover -s tests -v
kernel:
	$(IMAGE) kernel
preflight:
	$(IMAGE) preflight
iso-prepare:
	$(IMAGE) prepare $(OPTIONS)
iso:
	$(IMAGE) iso $(OPTIONS)
inspect:
	$(IMAGE) inspect "$(ISO)"
