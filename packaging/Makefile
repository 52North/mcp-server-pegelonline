.PHONY:	rpm clean source requirements

NAME = mcp-server-pegelonline
# use MCP_SERVER_VERSION if set, else fall back to the version in pyproject.toml.
VERSION ?= $(or $(MCP_SERVER_VERSION),$(shell sed -n 's/^version = "\(.*\)"/\1/p' $(PROJECT_ROOT)/pyproject.toml))
BUILD_NUMBER ?= 1
SOURCE_NAME = $(NAME)-$(VERSION)
SOURCE = $(SOURCE_NAME).tar.gz
SPEC = $(NAME).spec
TOPDIR = /tmp/$(NAME)-rpm
PWD = $(shell pwd)
PROJECT_ROOT = $(PWD)/..

rpm: source
	@rpmbuild -v -bb \
			--define "version $(VERSION)" \
			--define "build_number $(BUILD_NUMBER)" \
			--define "source $(SOURCE)" \
			--define "source_name $(SOURCE_NAME)" \
			--define "_sourcedir $(PWD)" \
			--define "_rpmdir $(PWD)/RPMS" \
			--define "_topdir $(TOPDIR)" \
			$(SPEC)

clean:
	@rm -rf $(TOPDIR) RPMS
	@rm -f $(SOURCE)

source: requirements.txt
	@tar czf $(SOURCE) -C $(PROJECT_ROOT) --transform "s,^,$(SOURCE_NAME)/," \
			--exclude=__pycache__ \
			pegelonline_mcp \
			LICENSE README.md pyproject.toml uv.lock \
			packaging/requirements.txt \
			packaging/$(NAME).service \
			packaging/mcp-server.env \
			packaging/log-config.yaml

# Hashed dependency list, exported from uv.lock (needs uv). Generated on demand
# if missing; run `make requirements` to force a refresh after changing deps.
requirements.txt:
	@cd $(PROJECT_ROOT) && uv export --frozen --no-dev --no-emit-project \
			--format requirements-txt -o packaging/requirements.txt

requirements:
	@rm -f requirements.txt
	@$(MAKE) requirements.txt
