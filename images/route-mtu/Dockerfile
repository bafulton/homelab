FROM --platform=$BUILDPLATFORM golang:1.27.4-alpine AS build
WORKDIR /src
COPY go.mod go.sum ./
RUN go mod download
COPY *.go ./
ENV CGO_ENABLED=0
RUN go test ./...
ARG TARGETARCH
RUN GOARCH=$TARGETARCH go build -trimpath -ldflags="-s -w" -o /route-mtu .

FROM scratch
COPY --from=build /route-mtu /route-mtu
ENTRYPOINT ["/route-mtu"]
