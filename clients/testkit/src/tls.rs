//! Certificates that exist only for one test run.

use std::sync::Arc;

use graviola::hashing::Sha256;
use graviola::key_agreement::p256::StaticPrivateKey;
use graviola::signing::ecdsa::{P256, SigningKey};
use rcgen::{
    BasicConstraints, CertificateParams, CertifiedIssuer, IsCa, KeyIdMethod, PKCS_ECDSA_P256_SHA256,
};
use rustls::pki_types::pem::PemObject;
use rustls::pki_types::{CertificateDer, PrivateKeyDer, PrivatePkcs8KeyDer};
use rustls::{ClientConfig, RootCertStore, ServerConfig};

struct Key {
    signer: SigningKey<P256>,
    public: Vec<u8>,
}

impl Key {
    fn new() -> Self {
        let private_key = StaticPrivateKey::new_random().expect("random numbers are available");
        Self {
            public: private_key.public_key_uncompressed().to_vec(),
            signer: SigningKey { private_key },
        }
    }

    fn der(&self) -> PrivateKeyDer<'static> {
        let mut space = [0; 512];
        let der = self.signer.to_pkcs8_der(&mut space).expect("a key fits");
        PrivatePkcs8KeyDer::from(der.to_vec()).into()
    }
}

impl rcgen::PublicKeyData for Key {
    fn der_bytes(&self) -> &[u8] {
        &self.public
    }

    fn algorithm(&self) -> &'static rcgen::SignatureAlgorithm {
        &PKCS_ECDSA_P256_SHA256
    }
}

impl rcgen::SigningKey for Key {
    fn sign(&self, message: &[u8]) -> Result<Vec<u8>, rcgen::Error> {
        let mut space = [0; 128];
        self.signer
            .sign_asn1::<Sha256>(&[message], &mut space)
            .map(<[u8]>::to_vec)
            .map_err(|_| rcgen::Error::RemoteKeyError)
    }
}

/// A certificate authority that nothing trusts unless a test says so.
pub struct Authority(CertifiedIssuer<'static, Key>);

impl Default for Authority {
    fn default() -> Self {
        Self::new()
    }
}

impl Authority {
    pub fn new() -> Self {
        let mut params = CertificateParams::new(Vec::new()).expect("no names are fine");
        params.is_ca = IsCa::Ca(BasicConstraints::Unconstrained);
        params.serial_number = Some(1.into());
        params.key_identifier_method = KeyIdMethod::PreSpecified(b"turul tests".to_vec());
        params
            .distinguished_name
            .push(rcgen::DnType::CommonName, "Turul client tests");
        Self(CertifiedIssuer::self_signed(params, Key::new()).expect("a key signs itself"))
    }

    pub fn pem(&self) -> String {
        self.0.pem()
    }

    /// Serves with a fresh certificate for the loopback names.
    pub(crate) fn server(&self) -> Arc<ServerConfig> {
        let names = vec!["127.0.0.1".to_owned(), "localhost".to_owned()];
        let key = Key::new();
        let mut params = CertificateParams::new(names).expect("the names are valid");
        params.serial_number = Some(2.into());
        params.use_authority_key_identifier_extension = true;
        params
            .extended_key_usages
            .push(rcgen::ExtendedKeyUsagePurpose::ServerAuth);
        let certificate = params.signed_by(&key, &self.0).expect("the issuer signs");
        let config = ServerConfig::builder_with_provider(provider())
            .with_safe_default_protocol_versions()
            .expect("the provider has the default versions")
            .with_no_client_auth()
            .with_single_cert(vec![certificate.der().clone()], key.der())
            .expect("the key belongs to the certificate");
        Arc::new(config)
    }
}

/// Trusts only the certificates in `pem`.
pub(crate) fn client(pem: &[u8]) -> Arc<ClientConfig> {
    let mut roots = RootCertStore::empty();
    for certificate in CertificateDer::pem_slice_iter(pem) {
        let certificate = certificate.expect("the CA file holds certificates");
        roots.add(certificate).expect("the certificate is usable");
    }
    let config = ClientConfig::builder_with_provider(provider())
        .with_safe_default_protocol_versions()
        .expect("the provider has the default versions")
        .with_root_certificates(roots)
        .with_no_client_auth();
    Arc::new(config)
}

fn provider() -> Arc<rustls::crypto::CryptoProvider> {
    Arc::new(rustls_graviola::default_provider())
}
