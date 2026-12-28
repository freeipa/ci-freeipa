# freeipa-ci full image (A2): the CI test lane.
#
# Base image + a dev-build of FreeIPA (one git SHA). The IPA packages are
# installed from local RPMs (built by the rpmbuild job for that SHA);
# everything else resolves from the distribution repos.
#
# Repo pinning (design layer 2): the IPA build was tested against a frozen
# repo state. When a dependency has since moved (e.g. samba 4.24.5 -> 4.24.6
# breaking freeipa-server-trust-ad's Provides requirement), pin it with
# PIN_SPECS so the IPA RPMs resolve against the tested versions:
#
#   --build-arg PIN_SPECS="samba-4.24.5-1.fc44 samba-libs-4.24.5-1.fc44"
#
# Pinned versions are installed first; dnf then leaves them in place while
# resolving the IPA RPMs. Without a pin the image is best-effort against the
# current repos.

ARG BASE=freeipa-ci/base:44
FROM ${BASE}

# Additional COPR repositories to enable before installing anything
# (space-separated OWNER/PROJECT names). Each becomes a dnf repo pointing
# at https://copr.fedorainstantcloud.org/coprs/<owner>/<project>/fedora-
# $releasever/$basearch/. This is the build-lane hook for baking non-distro
# packages (or a newer samba/389-ds than the distro carries) into the
# channel image without changing any preset: channel *creation* is
# customized here, while channel *use* (the preset's abstract
# `image: freeipa-<channel>` reference) stays untouched.
ARG COPR_REPOS=

# Space-separated NVR specs to install before the IPA RPMs (see above).
ARG PIN_SPECS=

# Space-separated dnf specs to install INSTEAD of the local IPA RPMs
# (build.sh --ipa-from-copr / --ipa-from-distro: IPA itself comes from the
# enabled COPR repos or from the distribution's own, so nothing is copied
# into /root/rpms and this branch installs the dnf specs -- default every
# IPA subpackage (the full server incl. freeipa-server-dns, the client, the
# python3-* bits and python3-ipatests), set by build.sh -- resolving against
# the enabled COPR + distro repos).
ARG IPA_DNF_SPECS=

# ipacta lane: the CA backend is ipacta instead of Dogtag.
#
# ipacta provides pki-ca, pki-kra, pki-acme and python3-pki -- what the
# IPA server packages actually require -- and conflicts with the Dogtag
# packages that provide the same. Installing it in the same transaction
# as the IPA packages is all it takes: dnf resolves the CA backend to
# ipacta and never pulls in Dogtag, nor the tomcat stack beneath it.
#
# Installing it afterwards does not work. Removing Dogtag from under an
# installed freeipa-server takes freeipa-server with it, and ipacta's
# own /usr/share/tomcat/bin/version.sh is a file conflict with
# tomcat-common that no erase flag resolves once both are unpacked.
#
# images/build.sh --ipacta-rpms DIR fills ipacta-rpms/ in the build
# context and sets this arg; the directory is empty for every other lane.
ARG IPACTA_RPMS=

# The build context is prepared by images/build.sh: it contains rpms/
# with the selected IPA RPMs for the target SHA, and ipacta-rpms/ with
# the CA backend packages when one was asked for.
COPY rpms/ /root/rpms/
COPY ipacta-rpms/ /root/ipacta-rpms/

RUN set -eux; \
    if [ -n "${COPR_REPOS}" ]; then \
        dnf -y install dnf-plugins-core; \
        for repo in ${COPR_REPOS}; do \
            dnf -y copr enable "$repo"; \
        done; \
        dnf makecache; \
    fi; \
    if [ -n "${PIN_SPECS}" ]; then \
        dnf -y install ${PIN_SPECS}; \
    fi; \
    ca_backend=; \
    if [ -n "${IPACTA_RPMS}" ]; then \
        ca_backend="$(echo /root/ipacta-rpms/*.rpm)"; \
    fi; \
    if [ -n "${IPA_DNF_SPECS}" ]; then \
        dnf -y install ${IPA_DNF_SPECS} ${ca_backend}; \
    else \
        dnf -y install /root/rpms/*.rpm ${ca_backend}; \
    fi; \
    if [ -n "${IPACTA_RPMS}" ]; then \
        rpm -q ipacta; \
        ! rpm -q dogtag-pki-server; \
    fi; \
    rm -rf /root/rpms /root/ipacta-rpms /var/cache/dnf/*

# Samba lane (design §3.3): freeipa-server-trust-ad and freeipa-client-samba
# come from the IPA RPM set; their samba-* dependencies resolve from the
# distro repos (4.24.x). python3-samba provides the server-side python
# bindings imported by the xmlrpc idrange tests; sudo is needed by the
# client-side sudo job.
RUN dnf -y install python3-samba sudo && rm -rf /var/cache/dnf/*

# pytest-html (4.2.0): the integration `run` passes --html/--self-contained-html
# so pytest writes a per-test captured stdout/stderr + traceback report
# (report.html) into the collected log tree; the `report` command's Per-test
# logs section parses it. pytest-html is not a dnf package, so install it via
# pip from the distro's python3-pip.
RUN dnf -y install python3-pip \
    && python3 -m pip install --no-cache-dir 'pytest-html==4.2.0' \
    && dnf -y clean all
