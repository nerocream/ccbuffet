import java.io.ByteArrayInputStream;
import java.io.InputStream;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.security.KeyStore;
import java.security.MessageDigest;
import java.security.PrivateKey;
import java.security.Signature;
import java.security.cert.Certificate;
import java.security.cert.CertificateFactory;
import java.util.Arrays;
import java.util.Base64;
import java.util.HexFormat;

/** Java 17+ source launcher. Only public DER and the detached signature leave the JDK. */
final class SignData {
    private static void check(boolean ok) {
        if (!ok) throw new IllegalArgumentException();
    }

    private static void checkPin(Certificate certificate, String expected) throws Exception {
        byte[] actual = MessageDigest.getInstance("SHA-256").digest(certificate.getEncoded());
        check(MessageDigest.isEqual(actual, HexFormat.of().parseHex(expected)));
    }

    private static void verify(byte[] payload, Certificate certificate, byte[] signature) throws Exception {
        Signature verifier = Signature.getInstance("SHA256withRSA");
        verifier.initVerify(certificate);
        verifier.update(payload);
        check(verifier.verify(signature));
    }

    public static void main(String[] args) {
        try {
            check(args.length >= 2);
            byte[] input = System.in.readNBytes(65536);
            check(input.length > 0 && input.length < 65536);
            if ("verify".equals(args[0])) {
                String[] fields = new String(input, StandardCharsets.US_ASCII).split("\n", -1);
                check(fields.length == 3);
                Base64.Decoder decoder = Base64.getDecoder();
                byte[] der = decoder.decode(fields[1]);
                Certificate cert = CertificateFactory.getInstance("X.509")
                    .generateCertificate(new ByteArrayInputStream(der));
                check(Arrays.equals(cert.getEncoded(), der));
                checkPin(cert, args[1]);
                verify(decoder.decode(fields[0]), cert, decoder.decode(fields[2]));
                return;
            }
            check("sign".equals(args[0]) && args.length == 3);
            check(new String(input, StandardCharsets.UTF_8)
                .startsWith("{\"kind\":\"ccbuffet-resources-v1\",\"package\":\"app.ccbuffet.park\","));
            char[] pass = System.getenv("CCBUFFET_SIGN_PASS").toCharArray();
            try (InputStream source = Files.newInputStream(Path.of(args[2]))) {
                KeyStore store = KeyStore.getInstance("PKCS12");
                store.load(source, pass);
                Certificate cert = store.getCertificate("ccbuffet");
                checkPin(cert, args[1]);
                Signature signer = Signature.getInstance("SHA256withRSA");
                signer.initSign((PrivateKey) store.getKey("ccbuffet", pass));
                signer.update(input);
                byte[] signature = signer.sign();
                verify(input, cert, signature);
                Base64.Encoder encoder = Base64.getEncoder();
                System.out.println(encoder.encodeToString(cert.getEncoded()));
                System.out.println(encoder.encodeToString(signature));
            } finally {
                Arrays.fill(pass, '\0');
            }
        } catch (Exception error) {
            System.err.println("Resource signature or signing identity check failed.");
            System.exit(1);
        }
    }
}
