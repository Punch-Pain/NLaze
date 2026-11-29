Name:           nlaze
Version:        0.6.0
Release:        1%{?dist}
Summary:        Intent-aware shell command correction harness
License:        Apache-2.0
URL:            https://github.com/Punch-Pain/NLaze
Source0:        %{url}/archive/refs/tags/v%{version}.tar.gz
Source1:        upstream.pub
Source2:        release.sig
Source3:        model.safetensors
BuildRequires:  cargo
BuildRequires:  rust
Requires:       python3
Requires:       fish
Requires:       bubblewrap

%description
NLaze is a per-user harness that corrects failed shell commands. It runs in the
user's own space and never escalates privileges.

%prep
%setup -q -n NLaze-%{version}

%build
cargo build --release --locked --manifest-path rust/nlaze-hook/Cargo.toml
cargo build --release --locked --manifest-path rust/nlaze-manifest/Cargo.toml

%install
install -d -m755 %{buildroot}%{_libdir}/nlaze/nlaze
install -d -m755 %{buildroot}%{_libdir}/nlaze/models
install -d -m755 %{buildroot}%{_bindir}
install -d -m755 %{buildroot}%{_localstatedir}/lib/nlaze
cp -r nlaze/. %{buildroot}%{_libdir}/nlaze/nlaze/
install -m755 packaging/bin/nlaze %{buildroot}%{_bindir}/nlaze
install -m755 rust/nlaze-hook/target/release/nlaze-hook %{buildroot}%{_bindir}/nlaze-hook
install -m755 rust/nlaze-manifest/target/release/nlaze-manifest %{buildroot}%{_bindir}/nlaze-manifest
install -m644 %{SOURCE1} %{buildroot}%{_libdir}/nlaze/upstream.pub
install -m644 %{SOURCE2} %{buildroot}%{_libdir}/nlaze/release.sig
install -m644 %{SOURCE3} %{buildroot}%{_libdir}/nlaze/models/model.safetensors

%files
%{_bindir}/nlaze
%{_bindir}/nlaze-hook
%{_bindir}/nlaze-manifest
%dir %{_libdir}/nlaze
%{_libdir}/nlaze/nlaze
%{_libdir}/nlaze/models
%{_libdir}/nlaze/upstream.pub
%{_libdir}/nlaze/release.sig
%dir %{_localstatedir}/lib/nlaze

%posttrans
/usr/bin/nlaze-manifest update || :

%changelog
* Sat Nov 29 2026 Punch Pain - 0.6.0-1
- Initial package
