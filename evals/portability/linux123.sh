# Source after changing to the repository root. Images are local, never pulled by the tests.
case "${DELIVER_LINUX_ARCH:-arm64}" in
  arm64) arch=arm64; digest=f0e216c245a1044e77982d24fd09991448bcd12648115cd6bf2ce1c3d63633a9 ;;
  amd64) arch=amd64; digest=c6d2b4f8115be78af2a07072f61cffbbb4d6c93b55a4712b922fb7391db6a2bc ;;
  *) echo "DELIVER_LINUX_ARCH must be arm64 or amd64" >&2; exit 2 ;;
esac
builder="rust:1.87-slim-bookworm@sha256:$digest"
runner="deliver-107:$arch"
